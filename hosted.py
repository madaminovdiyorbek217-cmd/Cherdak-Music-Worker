"""Stateless hosted music worker. Only the trusted Edge Function can call it."""
import asyncio, hmac, os, re, threading, time, logging
from http.server import ThreadingHTTPServer
from server import Handler, valid_wav, recognize, MAX
class Hosted:
    def __init__(self, secret, recognizer=recognize):
        if not re.fullmatch(r'[a-f0-9]{64}', secret):
            raise ValueError('Missing server secret')
        self.secret, self.recognizer = secret, recognizer
        self.slots = threading.BoundedSemaphore(2)
    def authorized(self, auth):
        return hmac.compare_digest(auth, 'Bearer '+self.secret)
class HostedHandler(Handler):
    def do_POST(self):
        if self.path != '/v1/recognize': return self.reply(404, {'status':'error'})
        g = self.server.gateway
        if not g.authorized(self.headers.get('Authorization','')): return self.reply(401, {'status':'error'})
        if not g.slots.acquire(blocking=False): return self.reply(503, {'status':'error'})
        try:
            n=int(self.headers.get('Content-Length','0'))
            if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type')!='audio/wav' or not 3244<=n<=MAX: return self.reply(400, {'status':'error'})
            b=self.rfile.read(n)
            if len(b)!=n or not valid_wav(b): return self.reply(400, {'status':'error'})
            result=asyncio.run(asyncio.wait_for(g.recognizer(b), timeout=53))
            self.reply(200, {'status':'success','result':result})
        except (ValueError,OSError):
            logging.warning('worker_request_invalid_or_socket_closed')
            self.close_connection=True
        except TimeoutError:
            logging.warning('worker_recognition_timeout')
            self.reply(503, {'status':'error'})
        except Exception as exc:
            logging.error('worker_recognition_failed type=%s', type(exc).__name__)
            self.reply(502, {'status':'error'})
        finally: g.slots.release()

def main():
    from shazamio import Shazam
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    server=ThreadingHTTPServer(('0.0.0.0',int(os.environ.get('PORT','10000'))),HostedHandler)
    server.gateway=Hosted(os.environ.get('CHERDAK_MUSIC_SERVER_SECRET',''))
    server.serve_forever()
if __name__=='__main__': main()
