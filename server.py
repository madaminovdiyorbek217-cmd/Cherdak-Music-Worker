"""Private ShazamIO gateway. Audio is held in memory only; serve behind TLS."""
import asyncio, datetime, hashlib, hmac, json, os, re, sqlite3, struct, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import closing
MAX = 384044
HEX = re.compile(r'[0-9a-f]{64}', re.I)

def valid_wav(data):
    if not 3244 <= len(data) <= MAX:
        return False
    try:
        riff, size, wave, fmt, fmtlen, codec, channels, rate, br, align, bits, tag, n = struct.unpack('<4sI4s4sIHHIIHH4sI', data[:44])
        return (riff, size, wave, fmt, fmtlen, codec, channels, rate, br, align, bits, tag, n) == (b'RIFF', len(data)-8, b'WAVE', b'fmt ', 16, 1, 1, 16000, 32000, 2, 16, b'data', len(data)-44) and n % 2 == 0
    except (struct.error, ValueError):
        return False

def normalize(result):
    if not isinstance(result, dict) or not isinstance(result.get('matches'), list):
        raise ValueError('Invalid recognition response')
    if not result['matches']:
        return None
    track = result.get('track') or {}
    title, artist = track.get('title'), track.get('subtitle', '')
    if not isinstance(title, str) or not title.strip():
        raise ValueError('Missing track title')
    return {'title': title.strip()[:250], 'artist': artist.strip()[:250] if isinstance(artist, str) else ''}

async def recognize(data):
    from shazamio import Shazam
    async with Shazam() as client:
        return normalize(await asyncio.wait_for(client.recognize(data), timeout=24))

class Gateway:
    def __init__(self, invite, database, recognizer=recognize, device_daily=20, global_daily=100, max_devices=20):
        if not HEX.fullmatch(invite):
            raise ValueError('CHERDAK_INVITE must contain 64 hex characters')
        self.invite, self.db, self.recognizer = invite, database, recognizer
        self.device_daily, self.global_daily, self.max_devices = device_daily, global_daily, max_devices
        self.slots = threading.BoundedSemaphore(2)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript('CREATE TABLE IF NOT EXISTS devices(id TEXT PRIMARY KEY, day TEXT NOT NULL, count INTEGER NOT NULL); CREATE TABLE IF NOT EXISTS daily(day TEXT PRIMARY KEY, count INTEGER NOT NULL);')

    def reserve(self, token, invite):
        if not HEX.fullmatch(token or ''):
            return 401
        key = hashlib.sha256(token.lower().encode()).hexdigest()
        day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        with closing(sqlite3.connect(self.db, timeout=5)) as c, c:
            c.execute('BEGIN IMMEDIATE')
            old = c.execute('SELECT day,count FROM devices WHERE id=?', (key,)).fetchone()
            if old is None and not hmac.compare_digest(invite or '', self.invite):
                return 401
            if old is None and c.execute('SELECT COUNT(*) FROM devices').fetchone()[0] >= self.max_devices:
                return 429
            n = old[1] if old and old[0] == day else 0
            global_n = c.execute('SELECT count FROM daily WHERE day=?', (day,)).fetchone()
            if n >= self.device_daily or (global_n and global_n[0] >= self.global_daily):
                return 429
            c.execute('INSERT INTO devices VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET day=excluded.day,count=excluded.count', (key, day, n+1))
            c.execute('INSERT INTO daily VALUES(?,1) ON CONFLICT(day) DO UPDATE SET count=count+1', (day,))
            c.execute('DELETE FROM daily WHERE day<>?', (day,))
        return 200

    def handle(self, token, invite, data):
        if not valid_wav(data):
            return 400, {'status':'error','error':'Invalid audio clip'}
        if not self.slots.acquire(blocking=False):
            return 503, {'status':'error','error':'Busy'}
        try:
            status = self.reserve(token, invite)
            if status != 200:
                return status, {'status':'error','error':'Unauthorized' if status==401 else 'Quota exceeded'}
            try:
                result = asyncio.run(self.recognizer(data))
                return 200, {'status':'success','result':result}
            except Exception:
                return 502, {'status':'error','error':'Recognition unavailable'}
        finally:
            self.slots.release()

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(12)
    def log_message(self, *args):
        pass
    def reply(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Connection','close')
        self.end_headers()
        self.wfile.write(data)
        self.close_connection=True
    def do_GET(self):
        if self.path == '/health':
            self.reply(200, {'provider':'shazamio','ready':True})
        else:
            self.reply(404, {'status':'error'})
    def do_POST(self):
        if self.path != '/v1/recognize':
            return self.reply(404, {'status':'error'})
        auth = self.headers.get('Authorization','')
        if not auth.startswith('Bearer ') or not HEX.fullmatch(auth[7:]):
            return self.reply(401, {'status':'error'})
        try:
            n = int(self.headers.get('Content-Length','0'))
            if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type') != 'audio/wav' or not 3244 <= n <= MAX:
                return self.reply(400, {'status':'error'})
            data = self.rfile.read(n)
            if len(data) != n:
                return self.reply(400, {'status':'error'})
            status, obj = self.server.gateway.handle(auth[7:], self.headers.get('X-Cherdak-Invite',''), data)
            self.reply(status, obj)
        except (OSError, ValueError, sqlite3.Error):
            self.close_connection=True

def main():
    from shazamio import Shazam  # fail at startup if dependency absent
    invite = os.environ.get('CHERDAK_INVITE','')
    gateway = Gateway(invite, os.environ.get('CHERDAK_DB','/data/quota.sqlite'))
    server = ThreadingHTTPServer((os.environ.get('BIND','127.0.0.1'), int(os.environ.get('PORT','8765'))), Handler)
    server.gateway = gateway
    server.serve_forever()

if __name__ == '__main__':
    main()
