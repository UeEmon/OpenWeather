"""A local stand-in for the three AI services, so the real SDKs can be exercised without keys or fees."""
import base64
import hashlib
import json
import urllib.parse
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cavok import providers


def sample(schema):
    """The smallest value that fits a JSON schema."""
    if 'enum' in schema:
        return schema['enum'][0]
    kind = schema['type']
    if kind == 'object':
        return {k: sample(v) for k, v in schema['properties'].items()}
    return {'array': [], 'string': 'てすと', 'integer': 0, 'boolean': True}[kind]


WAV = providers.wav_bytes(b'\1\0' * 24000, 24000)  # one second


class FakeAI:
    def __init__(self, reply=lambda schema: sample(schema), pieces=('一つ目、', '二つ目。')):
        self.requests, self.failures, outer = [], [], self
        self.challenge, self.ended, self.unpaid = None, 'stop', False  # OpenRouter's: the one that was sent to its screen, how an answer ends, whether nothing was paid in
        self.batched, self.stuck, self.deleted = {}, False, []  # {provider: the request in the batch}; stuck: no batch is ever done

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                if self.path == '/v1/files':  # a form with one line of JSON in it
                    outer.batched['openai'] = json.loads(next(l for l in raw.split(b'\r\n') if l.startswith(b'{')))['body']
                    return self.told({'id': 'file-in', 'object': 'file', 'bytes': 1, 'created_at': 0, 'filename': 'x', 'purpose': 'batch', 'status': 'processed'})
                body = json.loads(raw or b'{}')
                outer.requests.append((self.path, body))
                if self.path.startswith('/api/v1/') or self.path == '/own/v1/chat/completions':  # the organisation's own server speaks the same way
                    return self.router(body)
                if 'atch' in self.path:
                    return self.batch(body)
                if '/messages' in self.path:
                    schema = body['output_config'].get('format', {}).get('schema')
                    self.claude([json.dumps(reply(schema), ensure_ascii=False)] if schema else pieces)
                elif '/responses' in self.path:
                    schema = (body.get('text') or {}).get('format', {}).get('schema')
                    self.openai(json.dumps(reply(schema), ensure_ascii=False) if schema else None)
                elif 'speechConfig' in body.get('generationConfig', {}):
                    self.gemini_speech()
                else:
                    schema = body['generationConfig'].get('responseJsonSchema') if 'generationConfig' in body else None
                    self.gemini([json.dumps(reply(schema), ensure_ascii=False)] if schema else pieces)

            def router(self, body):
                """OpenRouter, for all three AIs."""
                if outer.failures:
                    code, message = outer.failures.pop(0)
                    return self.answer(json.dumps({'error': {'code': code, 'message': message}}).encode(), code=code)
                if self.path.endswith('/auth/keys'):
                    right = base64.urlsafe_b64encode(hashlib.sha256(body['code_verifier'].encode()).digest()).decode().rstrip('=') == outer.challenge
                    return self.told({'key': 'sk-or-v1-secret-7777', 'user_id': 'u'}) if right else self.answer(b'{"error": {"code": 403, "message": "Invalid code"}}', code=403)
                if self.path.endswith('/audio/speech'):
                    return self.answer(b'\1\0' * 24000, 'audio/pcm;rate=24000')
                schema = (body.get('response_format') or {}).get('json_schema', {}).get('schema')
                texts = [json.dumps(reply(schema), ensure_ascii=False)] if schema else pieces
                chunk = lambda choices, **more: {'id': 'c', 'object': 'chat.completion.chunk', 'created': 0, 'model': body['model'], 'choices': choices, **more}
                items = [*(chunk([{'index': 0, 'delta': {'role': 'assistant', 'content': t}, 'finish_reason': None}]) for t in texts), chunk([{'index': 0, 'delta': {}, 'finish_reason': outer.ended}]),
                         chunk([], **({'service_tier': body['service_tier']} if 'service_tier' in body else {}), usage={'prompt_tokens': 321, 'completion_tokens': 2, 'total_tokens': 323, 'cost': 0.0123, 'prompt_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': 40}})]
                self.answer((': OPENROUTER PROCESSING\n\n' + ''.join(f'data: {json.dumps(i, ensure_ascii=False)}\n\n' for i in items) + 'data: [DONE]\n\n').encode(), 'text/event-stream')

            def do_GET(self):
                if self.path.startswith('/auth?'):  # a person who allows it at once
                    asked = {k: v[0] for k, v in urllib.parse.parse_qs(self.path.split('?', 1)[1]).items()}
                    outer.challenge = asked['code_challenge']
                    self.send_response(302)
                    self.send_header('Location', asked['callback_url'] + '?code=once')
                    return self.end_headers()
                if self.path == '/own/v1/models':
                    return self.told({'object': 'list', 'data': [{'id': m, 'object': 'model', 'created': 0, 'owned_by': 'x'} for m in ('eyes', 'judge')]})
                if self.path == '/api/v1/key':
                    return self.told({'data': {'is_free_tier': outer.unpaid}})
                if '/models/' in self.path:
                    outer.requests.append((self.path, {}))
                    if outer.failures:
                        code, message = outer.failures.pop(0)
                        return self.answer(json.dumps({'error': {'code': code, 'message': message, 'status': 'X', 'type': 'x'}}).encode(), code=code)
                    return self.told({'id': 'x', 'type': 'model', 'object': 'model', 'display_name': 'x', 'created_at': '2026-01-01T00:00:00Z' if 'claude' in self.path else 0, 'created': 0, 'owned_by': 'x', 'name': 'models/x'})
                self.batch(None)

            def do_DELETE(self):
                outer.deleted.append(self.path.rsplit('/', 1)[1])
                self.told({'id': 'x', 'object': 'file', 'deleted': True})

            def told(self, data):
                self.answer(json.dumps(data, ensure_ascii=False).encode())

            def batch(self, body):
                """The batch services: made with POST, looked at with GET."""
                usage, done = {'input_tokens': 321, 'output_tokens': 2}, not outer.stuck
                if '/messages/batches' in self.path:
                    if self.path.endswith('/results'):
                        request = outer.batched['claude']
                        message = {'id': 'm', 'type': 'message', 'role': 'assistant', 'model': request['model'], 'stop_reason': 'end_turn', 'stop_sequence': None, 'usage': usage,
                                   'content': [{'type': 'text', 'text': json.dumps(reply(request['output_config']['format']['schema']), ensure_ascii=False)}]}
                        return self.answer((json.dumps({'custom_id': 'cavok', 'result': {'type': 'succeeded', 'message': message}}) + '\n').encode(), 'application/x-jsonl')
                    if body and 'requests' in body:
                        outer.batched['claude'] = body['requests'][0]['params']
                    return self.told({'id': 'msgbatch_1', 'type': 'message_batch', 'processing_status': 'ended' if done and body is None else 'in_progress', 'results_url': outer.url + '/v1/messages/batches/msgbatch_1/results',
                                      'request_counts': {'processing': 0, 'succeeded': 1, 'errored': 0, 'canceled': 0, 'expired': 0}, 'created_at': '2026-12-24T00:00:00Z', 'expires_at': '2026-12-25T00:00:00Z'})
                if '/files/' in self.path:
                    text = json.dumps(reply(outer.batched['openai']['text']['format']['schema']), ensure_ascii=False)
                    answer = {'id': 'r', 'object': 'response', 'created_at': 0, 'model': outer.batched['openai']['model'], 'status': 'completed', 'usage': {**usage, 'input_tokens_details': {'cached_tokens': 0}, 'total_tokens': 323},
                              'output': [{'type': 'message', 'id': 'm', 'role': 'assistant', 'status': 'completed', 'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}]}
                    return self.answer((json.dumps({'custom_id': 'cavok', 'response': {'status_code': 200, 'body': answer}, 'error': None}) + '\n').encode())
                if '/batches' in self.path and self.path.startswith('/v1/'):
                    return self.told({'id': 'batch_1', 'object': 'batch', 'endpoint': '/v1/responses', 'input_file_id': 'file-in', 'completion_window': '24h', 'created_at': 0,
                                      **({'status': 'completed', 'output_file_id': 'file-out'} if done and body is None else {'status': 'in_progress'})})
                if body and 'batch' in body:
                    outer.batched['gemini'] = body['batch']['inputConfig']['requests']['requests'][0]['request']
                state = {'name': 'batches/1', 'metadata': {'state': 'BATCH_STATE_SUCCEEDED' if done and body is None else 'BATCH_STATE_RUNNING'}}
                if done and body is None:
                    text = json.dumps(reply(outer.batched['gemini']['generationConfig']['responseJsonSchema']), ensure_ascii=False)
                    found = {'candidates': [{'content': {'role': 'model', 'parts': [{'text': text}]}, 'finishReason': 'STOP'}], 'usageMetadata': {'promptTokenCount': 321, 'candidatesTokenCount': 2}}
                    state.update(done=True, response={'inlinedResponses': {'inlinedResponses': [{'response': found}]}})
                    state['metadata']['output'] = {'inlinedResponses': {'inlinedResponses': [{'response': found}]}}
                self.told(state)

            def events(self, items):
                raw = ''.join((f"event: {i['type']}\n" if 'type' in i else '') + f'data: {json.dumps(i, ensure_ascii=False)}\n\n' for i in items).encode()
                self.answer(raw, 'text/event-stream')

            def answer(self, raw, kind='application/json', code=200):
                self.send_response(code)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def claude(self, parts):
                message = {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': body_model(outer), 'content': [], 'stop_reason': None,
                           'stop_sequence': None, 'usage': {'input_tokens': 1, 'cache_read_input_tokens': 20, 'cache_creation_input_tokens': 300, 'output_tokens': 1}}
                self.events([{'type': 'message_start', 'message': message}, {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
                             *({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': p}} for p in parts),
                             {'type': 'content_block_stop', 'index': 0},
                             {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn', 'stop_sequence': None}, 'usage': {'output_tokens': 2}}, {'type': 'message_stop'}])

            def openai(self, text):
                base = {'id': 'r', 'object': 'response', 'created_at': 0, 'model': body_model(outer), 'service_tier': outer.requests[-1][1].get('service_tier', 'default'), 'status': 'completed', 'parallel_tool_calls': True, 'tool_choice': 'auto', 'tools': [], 'output': [],
                        'usage': {'input_tokens': 321, 'input_tokens_details': {'cached_tokens': 20, 'cache_write_tokens': 40}, 'output_tokens': 2, 'output_tokens_details': {'reasoning_tokens': 1}, 'total_tokens': 323}}
                if text is None:
                    deltas = [{'type': 'response.output_text.delta', 'delta': p, 'item_id': 'i', 'output_index': 0, 'content_index': 0, 'sequence_number': n, 'logprobs': []} for n, p in enumerate(pieces)]
                    return self.events([*deltas, {'type': 'response.completed', 'response': base, 'sequence_number': 9}])
                base['output'] = [{'type': 'message', 'id': 'm', 'role': 'assistant', 'status': 'completed', 'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}]
                self.answer(json.dumps(base).encode())

            def gemini(self, parts):
                chunk = lambda p: {'candidates': [{'content': {'role': 'model', 'parts': [{'text': p}]}, 'finishReason': 'STOP'}],
                                   'usageMetadata': {'promptTokenCount': 321, 'cachedContentTokenCount': 20, 'candidatesTokenCount': 1, 'thoughtsTokenCount': 1}}
                if 'stream' in self.path:
                    raw = ''.join(f'data: {json.dumps(chunk(p))}\r\n\r\n' for p in parts).encode()
                    return self.answer(raw, 'text/event-stream')
                self.answer(json.dumps(chunk(''.join(parts))).encode())

            def gemini_speech(self):
                if '/v1beta/' not in self.path:  # as the real service answers
                    return self.answer(b'{"error": {"code": 400, "message": "Unknown name \\"speechConfig\\"", "status": "INVALID_ARGUMENT"}}', code=400)
                if outer.failures:
                    code, message = outer.failures.pop(0)
                    return self.answer(json.dumps({'error': {'code': code, 'message': message, 'status': 'X'}}).encode(), code=code)
                self.answer(json.dumps({'candidates': [{'content': {'role': 'model', 'parts': [{'inlineData': {'mimeType': 'audio/wav', 'data': base64.b64encode(WAV).decode()}}]}}]}).encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def body_model(fake):
    return fake.requests[-1][1].get('model', '')
