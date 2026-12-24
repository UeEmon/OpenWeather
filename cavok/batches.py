"""The same questions to the AIs through their batch services: half the price, an answer when they get to it.

Most batches come back within an hour, but the services only promise a day. So every wait has an end: a Patience
says until when, and can be cut short from the screen. The caller then asks again in the ordinary way.
"""
import io
import json
import logging
import threading
import time

LOOK = 30  # seconds between two looks at a batch


class Late(RuntimeError):
    """The wait is over and there is no answer."""


class Patience:
    def __init__(self, until):
        """until: epoch seconds. answered: something came back in time, so the work is worth going on with."""
        self.until, self.hurry, self.answered = until, threading.Event(), False

    def open(self):
        return time.time() < self.until and not self.hurry.is_set()


def ask(provider, key, request, patience):
    """The answer in the shape the ordinary call gives it. Raises Late, or whatever went wrong."""
    send, look, stop, fetch = {'claude': claude, 'openai': openai, 'gemini': gemini}[provider](key, request)
    job = send()
    logging.info('batch %s sent to %s', job, provider)
    while True:
        over = not patience.open()
        try:
            if look(job):
                answer = fetch(job)
                patience.answered = True
                return answer
        except Exception as exc:
            if not passing(exc):
                raise
            logging.warning('batch %s: %s', job, type(exc).__name__)
        if over:
            try:
                stop(job)  # what has not been started is not charged
            except Exception as exc:
                logging.warning('batch %s not cancelled: %s', job, type(exc).__name__)
            raise Late('割安の処理が時間内に終わりませんでした。')
        patience.hurry.wait(max(0.01, min(LOOK, patience.until - time.time())))


def passing(exc):
    """No connection just now, or a service that is busy: worth another look."""
    code = getattr(exc, 'status_code', None) or getattr(exc, 'code', None)
    return isinstance(exc, OSError) or any(c.__name__ in ('APIConnectionError', 'TransportError') for c in type(exc).__mro__) or isinstance(code, int) and (code >= 500 or code == 429)


def claude(key, request):
    import anthropic
    calls = anthropic.Anthropic(api_key=key).messages.batches

    def fetch(job):
        result = next(iter(calls.results(job))).result
        if result.type != 'succeeded':
            raise RuntimeError(f'batch {result.type}')
        return result.message
    return (lambda: calls.create(requests=[{'custom_id': 'cavok', 'params': request}]).id,
            lambda job: calls.retrieve(job).processing_status == 'ended', calls.cancel, fetch)


def openai(key, request):
    import openai as sdk
    from openai.types.responses import Response
    client, files = sdk.OpenAI(api_key=key), []

    def send():
        line = json.dumps({'custom_id': 'cavok', 'method': 'POST', 'url': '/v1/responses', 'body': request}, ensure_ascii=False)
        files.append(client.files.create(file=('cavok.jsonl', io.BytesIO(line.encode())), purpose='batch').id)
        return client.batches.create(input_file_id=files[0], endpoint='/v1/responses', completion_window='24h').id

    def look(job):
        batch = client.batches.retrieve(job)
        if batch.status in ('failed', 'expired', 'cancelled'):
            clean()
            raise RuntimeError(f'batch {batch.status}')
        files[1:] = [f for f in (batch.output_file_id, batch.error_file_id) if f]
        return batch.status == 'completed'

    def fetch(job):
        text = client.files.content(files[1]).text if len(files) > 1 else '{}'
        clean()
        answer = json.loads(text.splitlines()[0]).get('response') or {}
        if answer.get('status_code') != 200:
            raise RuntimeError(f"batch answer {answer.get('status_code')}")
        return Response.construct(**answer['body'])

    def clean():
        """The files hold the flight and the charts; they are not left with the service."""
        for name in files:
            try:
                client.files.delete(name)
            except Exception as exc:
                logging.warning('batch file not deleted: %s', type(exc).__name__)

    def stop(job):
        try:
            client.batches.cancel(job)
        finally:
            clean()
    return send, look, stop, fetch


def gemini(key, request):
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=key, http_options=types.HttpOptions(api_version='v1beta'))  # where the batch service is documented

    def look(job):
        state = client.batches.get(name=job).state.name
        if state in ('JOB_STATE_FAILED', 'JOB_STATE_CANCELLED', 'JOB_STATE_EXPIRED'):
            raise RuntimeError(f'batch {state}')
        return state in ('JOB_STATE_SUCCEEDED', 'JOB_STATE_PARTIALLY_SUCCEEDED')

    def fetch(job):
        found = client.batches.get(name=job).dest.inlined_responses[0]
        if not found.response:
            raise RuntimeError('batch answer missing')
        return found.response
    asked = types.InlinedRequest(contents=[types.Content(role='user', parts=request['contents'])], config=request['config'])
    return lambda: client.batches.create(model=request['model'], src=[asked]).name, look, lambda job: client.batches.cancel(name=job), fetch
