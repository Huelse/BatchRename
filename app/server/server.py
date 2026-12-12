from contextlib import closing
import http.client
import json
import mimetypes
import os
import re
import signal
import socket
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import UnixStreamServer

from history import HistoryKind, database, delete_history, get_batch, history_detail, history_items
from engine import directory, execute, name_valid, preview

APP = Path(__file__).resolve().parents[1]
PREFIX = '/app/BatchRename'
HISTORY_KINDS = {kind.name.lower(): kind for kind in HistoryKind}


def trim_api(method, **params):
    data = dict(reqId=uuid.uuid4().hex, req=method, appName='BatchRename', data=params)
    with closing(http.client.HTTPConnection('localhost')) as conn:
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(5)
        conn.sock.connect('/var/run/trim_open_gateway_apiscope.socket')
        conn.request('POST', '/api/v1/trimapp', json.dumps(data), {
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + os.environ['TRIM_API_TOKEN']})
        response = conn.getresponse()
        if response.status != 200:
            raise PermissionError(f'飞牛接口 {method} 请求失败（HTTP {response.status}）')
        payload = json.load(response)
        if payload.get('code') != 0:
            raise PermissionError(f"飞牛接口 {method} 返回错误码 {payload.get('code')}")
        return payload.get('data')


def check_acl(uid, paths):
    result = {}
    for i in range(0, len(paths), 200):
        entries = trim_api('trim.file.checkUserACL', uid=uid, path=paths[i:i + 200])
        if isinstance(entries, dict):
            entries = entries.get('result')
        if not isinstance(entries, list):
            raise PermissionError('飞牛未返回有效的文件权限列表')
        for item in entries:
            if isinstance(item, dict) and isinstance(item.get('path'), str):
                result[item['path'].rstrip('/') or '/'] = item
    return result


def user_roots(uid):
    data = trim_api('trim.file.getUserAccessibleFolders', uid=uid)
    paths = data.get('paths', data.get('result')) if isinstance(data, dict) else data
    if not isinstance(paths, list):
        return []
    roots = []
    for entry in paths:
        path = entry.get('path') if isinstance(entry, dict) else entry
        if isinstance(path, str) and path.startswith('/') and not path.startswith('//') and '..' not in path.split('/'):
            path = os.path.normpath(path)
            if path != '/':
                roots.append(path)
    return roots


def dispatch(db, uid, action, data, acl):
    if not isinstance(data, dict):
        raise ValueError('请求内容必须是对象')
    if action in ('history', 'history-detail'):
        offset = data.get('offset', 0)
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError('无效的分页位置')
    if action in ('undo', 'delete-history', 'history-detail'):
        item_id = data.get('id')
        if type(item_id) is not int or not 0 < item_id < 2**63:
            raise ValueError('无效的记录编号')
    if action == 'history-detail':
        return history_detail(db, uid, item_id, offset)
    roots = [os.path.normpath(p) for p in os.getenv('TRIM_DATA_ACCESSIBLE_PATHS', '').split(':')
             if p.startswith('/') and os.path.normpath(p) != '/']
    if action == 'roots':
        try:
            roots = list(dict.fromkeys(roots + user_roots(uid)))
        except (OSError, http.client.HTTPException):
            if not roots:
                raise
        rights = acl(roots)
        return [p for p in roots if rights.get(p, {}).get('readable')]
    if action in ('history', 'delete-history'):
        try:
            kind = HISTORY_KINDS[data.get('kind', 'rename')]
        except (KeyError, TypeError):
            raise ValueError('无效的历史类型') from None
        if action == 'history':
            paged = data.get('paged', False)
            query = data.get('query', '')
            if not isinstance(query, str) or not name_valid(query) or type(paged) is not bool:
                raise ValueError('无效的历史查询参数')
            items = history_items(db, uid, kind, query, offset, 21 if paged else 20)
            return dict(records=items[:20], more=len(items) > 20) if paged else items
        delete_history(db, uid, kind, data.get('id'))
        return {}
    if action == 'undo':
        path, changes = get_batch(db, uid, data.get('id'))
    else:
        path = data.get('path')
        if not isinstance(path, str) or not name_valid(path) or '\0' in path:
            raise ValueError('无效的目录路径')
        if action == 'apply' and not isinstance(data.get('digest'), str):
            raise ValueError('缺少预览摘要')

    def authorized(folders):
        return any(path == root or path.startswith(root + '/') for root in folders)

    if os.path.normpath(path) != path or not path.startswith('/') or path.startswith('//'):
        raise PermissionError('目录路径无效，请重新选择')
    # Re-read personal grants for each operation, including undo after revocation.
    if not authorized(roots) and not authorized(user_roots(uid)):
        raise PermissionError('飞牛授权列表中没有该目录，请确认授权后刷新')
    root_access = acl([path]).get(path, {})
    if not root_access.get('readable'):
        raise PermissionError('当前用户没有该目录的读取权限')
    if action == 'undo':
        return execute(db, uid, path, changes, acl, data['id'])
    if action == 'folders':
        with directory(path) as fd:
            with os.scandir(fd) as entries:
                folders = sorted(os.path.join(path, e.name) for e in entries
                                 if e.is_dir(follow_symlinks=False) and name_valid(e.name))
        rights = acl(folders)
        return [p for p in folders if rights.get(p, {}).get('readable')]
    if action not in ('preview', 'apply'):
        raise ValueError('未知请求')
    signal.alarm(20)
    try:
        result = preview(path, data.get('options'), acl, root_access)
    finally:
        signal.alarm(0)
    if action == 'preview':
        for row in result['rows']:
            del row['identity']
        return result
    rows = [r for r in result['rows'] if r['active']]
    if not rows or any(r['error'] for r in rows) or data['digest'] != result['digest']:
        raise ValueError('预览已变化或存在冲突，请刷新后重试')
    return execute(db, uid, path, rows, acl, search=data['options'].get('search'))


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def address_string(self):
        return 'gateway'

    def log_request(self, code='-', size='-'):
        # Callback query parameters contain the authorization state and user path.
        route = getattr(self, 'path', '').partition('?')[0]
        self.log_message('%s %s %s', self.command, route, code)

    def respond(self, data, status=200, mime='application/json'):
        content = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        route = self.path.split('?')[0]
        for name in ('index.html', 'style.css', 'app.js', 'logo.png', 'auth-callback.html', 'vendor/trim-web-app.js'):
            if route == PREFIX + '/' + name or (name == 'index.html' and route in (PREFIX, PREFIX + '/')):
                return self.respond((APP / 'www' / name).read_bytes(), mime=mimetypes.guess_type(name)[0])
        self.send_error(404)

    def do_POST(self):
        uid = self.headers.get('X-Trim-Userid', '')
        if not uid.isdecimal() or self.headers.get('X-BatchRename') != '1' or not self.path.startswith(PREFIX + '/api/'):
            return self.respond(dict(error='需要通过飞牛网关登录'), 403)
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 8388608:
                raise ValueError('请求过大')
            data = json.loads(self.rfile.read(size))
            user = int(uid)
            result = dispatch(self.server.db, user, self.path.split('/')[-1], data,
                              lambda paths: check_acl(user, paths))
        except PermissionError as exc:
            if exc.errno is not None:
                if self.path.endswith(('/preview', '/folders')):
                    message = '应用无法读取所选目录，请检查应用的目录读取权限'
                else:
                    message = '文件系统拒绝访问，请检查应用的目录权限'
            else:
                message = str(exc) or '当前用户没有操作权限，请检查文件和目录权限'
            return self.respond(dict(error=message), 403)
        except FileExistsError:
            return self.respond(dict(error='目标已存在，已停止操作'), 409)
        except TimeoutError:
            return self.respond(dict(error='超时，请缩小范围或简化正则表达式'), 408)
        except (ValueError, re.error) as exc:
            return self.respond(dict(error=str(exc)), 400)
        except OSError:
            return self.respond(dict(error='文件访问失败，请检查目录、文件状态与系统接口'), 409)
        except Exception as exc:
            self.log_error('%s', type(exc).__name__)
            return self.respond(dict(error='请求失败，请检查参数与应用日志'), 500)
        self.respond(result)


def timeout(*_):
    raise TimeoutError


if __name__ == '__main__':
    signal.signal(signal.SIGALRM, timeout)
    # Serialize requests so verification and mutation cannot interleave.
    with UnixStreamServer(str(APP / 'app.sock'), Handler) as server:
        server.db = database(Path(os.environ['TRIM_PKGVAR']) / 'history.db')
        os.chmod(APP / 'app.sock', 0o666)
        # Finish the current batch before honoring a normal stop request.
        stopping = False

        def stop(*_):
            global stopping
            stopping = True

        signal.signal(signal.SIGTERM, stop)
        server.timeout = 0.3
        while not stopping:
            server.handle_request()
