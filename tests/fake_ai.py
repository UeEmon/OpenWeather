"""A local stand-in for the three AI services, so the real SDKs can be exercised without keys or fees."""
import base64
import json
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

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.requests.append((self.path, body))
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
                base = {'id': 'r', 'object': 'response', 'created_at': 0, 'model': body_model(outer), 'status': 'completed', 'parallel_tool_calls': True, 'tool_choice': 'auto', 'tools': [], 'output': [],
                        'usage': {'input_tokens': 321, 'input_tokens_details': {'cached_tokens': 20}, 'output_tokens': 2, 'output_tokens_details': {'reasoning_tokens': 1}, 'total_tokens': 323}}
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
