"""Codex CLI helpers shared by codex.test.py and codex-root.test.py: a local fake Responses API (zero real Codex API
usage) and Codex's own hook trust state for scratch user hooks."""
import http.server
import json
import select
import subprocess


def rpc_hooks(cli, temp, env, **popen_kwargs):
    """Get scratch user hook hashes the same way the CLI's trust review does."""
    with subprocess.Popen([cli, 'app-server'], env=env, cwd=temp, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **popen_kwargs) as proc:
        def request(identifier, method, params):
            proc.stdin.write((json.dumps({'id': identifier, 'method': method, 'params': params}) + '\n').encode())
            proc.stdin.flush()
            for _ in range(50):
                if not select.select([proc.stdout], [], [], 5)[0]:
                    raise RuntimeError(f'app-server timed out on {method}')
                line = proc.stdout.readline()
                if not line:
                    raise RuntimeError(f'app-server exited before answering {method}')
                reply = json.loads(line)
                if reply.get('id') == identifier:
                    return reply['result']
            raise RuntimeError(f'app-server did not answer {method}')

        try:
            request(1, 'initialize', {'clientInfo': {'name': 'agent-guards-test', 'version': '1'}})
            proc.stdin.write(b'{"method":"initialized"}\n')
            proc.stdin.flush()
            return request(2, 'hooks/list', {'cwds': [str(temp)]})['data'][0]['hooks']
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def trust_hooks_toml(entries):
    """Format Codex's normal [hooks.state.<key>] trust entries for the listed user hooks."""
    return ''.join(
        f'\n[hooks.state.{json.dumps(entry["key"])}]\n'
        f'trusted_hash = {json.dumps(entry["currentHash"])}\n'
        for entry in entries
    )


class Responses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(body)
        idx = len(self.server.requests) - 1
        if idx < len(self.server.commands):
            item = {'id': f'fc_{idx + 1}', 'type': 'function_call', 'call_id': f'call_{idx + 1}',
                    'name': 'exec_command',
                    'arguments': json.dumps({'cmd': self.server.commands[idx], 'login': False})}
        else:
            item = {'id': f'msg_{idx + 1}', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                    'content': [{'type': 'output_text', 'text': 'Done', 'annotations': []}]}
        events = [{'type': 'response.output_item.added', 'output_index': 0, 'item': item},
                  {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
                  {'type': 'response.completed', 'response': {'id': f'resp_{idx + 1}', 'output': [item]}}]
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for event in events:
            self.wfile.write(f'data: {json.dumps(event)}\n\n'.encode())
