import base64, hashlib, http.server, os, re, shutil, subprocess, sys, tempfile, threading
import imageio_ffmpeg
import webview

NOWIN = 0x08000000 if os.name == "nt" else 0
CACHE = os.path.join(tempfile.gettempdir(), "montage_cache")
PORT = 0


def res(p):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, p)


class H(http.server.BaseHTTPRequestHandler):
    """خادم محلي صغير يقدّم نسخ المعاينة مع دعم Range حتى يعمل التنقل داخل الفيديو."""

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            with open(res("index.html"), "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        name = os.path.basename(path)
        p = os.path.join(CACHE, name)
        if not os.path.isfile(p):
            self.send_error(404)
            return
        size = os.path.getsize(p)
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m:
            if m.group(1):
                start = int(m.group(1))
            if m.group(2):
                end = min(int(m.group(2)), size - 1)
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        else:
            self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        with open(p, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                b = f.read(min(65536, left))
                if not b:
                    break
                try:
                    self.wfile.write(b)
                except Exception:
                    break
                left -= len(b)


def start_server():
    os.makedirs(CACHE, exist_ok=True)
    try:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 47931), H)
    except OSError:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def probe(ff, path):
    r = subprocess.run([ff, "-i", path], capture_output=True, creationflags=NOWIN)
    t = r.stderr.decode(errors="ignore")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0
    s = re.search(r", (\d{2,5})x(\d{2,5})", t)
    return dur, ((int(s[1]), int(s[2])) if s else (0, 0)), "Audio:" in t


def atempo(sp):
    s = ""
    while sp > 2:
        s += ",atempo=2.0"
        sp /= 2
    while sp < 0.5:
        s += ",atempo=0.5"
        sp *= 2
    return s + ",atempo=%s" % sp


class Api:
    def __init__(self):
        self.tmp = None
        self.out = None
        self.fps = 30

    def _dlg(self, kind):
        fd = getattr(webview, "FileDialog", None)
        return getattr(fd, kind, None) or getattr(webview, kind + "_DIALOG")

    # ---- الفيديو
    def base(self):
        return "http://127.0.0.1:%d" % PORT

    def proc(self, path):
        """يحوّل أي صيغة فيديو إلى نسخة MP4 (H.264) خفيفة تعمل في المعاينة، ويخزّنها مؤقتاً."""
        os.makedirs(CACHE, exist_ok=True)
        st = os.stat(path)
        key = hashlib.sha1(("%s|%s|%s" % (path, st.st_mtime, st.st_size)).encode()).hexdigest()[:16]
        pf = key + ".mp4"
        out = os.path.join(CACHE, pf)
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        if not os.path.isfile(out):
            vf = "scale=w='if(gt(iw,ih),min(1280,iw),-2)':h='if(gt(iw,ih),-2,min(1280,ih))'"
            r = subprocess.run([ff, "-y", "-i", path, "-map", "0:v:0", "-map", "0:a:0?", "-vf", vf,
                                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-g", "10",
                                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                                "-movflags", "+faststart", out], capture_output=True, creationflags=NOWIN)
            if r.returncode != 0:
                if os.path.isfile(out):
                    os.remove(out)
                return {"err": 1, "name": os.path.basename(path)}
        dur, (w, h), aud = probe(ff, out)
        return {"pf": pf, "src": path, "name": os.path.basename(path), "dur": dur, "w": w, "h": h, "audio": aud}

    def import_video(self):
        ft = ("Video (*.mp4;*.mov;*.mkv;*.avi;*.webm;*.flv;*.wmv;*.m4v;*.3gp;*.mpg;*.mpeg;*.ts;*.mts;*.ogv)",
              "All files (*.*)")
        r = webview.windows[0].create_file_dialog(self._dlg("OPEN"), allow_multiple=True, file_types=ft)
        return [self.proc(p) for p in (r or [])]

    def ensure(self, path):
        return self.proc(path) if path and os.path.isfile(path) else {"err": 1}

    # ---- التصدير
    def begin(self, fps):
        r = webview.windows[0].create_file_dialog(self._dlg("SAVE"), save_filename="video.mp4")
        if not r:
            return False
        self.out = r if isinstance(r, str) else r[0]
        if not self.out.lower().endswith(".mp4"):
            self.out += ".mp4"
        self.tmp = tempfile.mkdtemp()
        self.fps = int(fps)
        return True

    def cancel(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        return True

    def frame(self, i, data):
        with open(os.path.join(self.tmp, "%06d.jpg" % i), "wb") as f:
            f.write(base64.b64decode(data.split(",", 1)[1]))
        return True

    def finish(self, au=None):
        ff = imageio_ffmpeg.get_ffmpeg_exe()
        base = [ff, "-y", "-framerate", str(self.fps), "-i", os.path.join(self.tmp, "%06d.jpg")]
        pad = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
        enc = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18"]
        run = lambda c: subprocess.run(c, capture_output=True, creationflags=NOWIN)
        note, r = "ok", None
        if au:
            cmd, fc, labs = list(base), ["[0:v]%s[vout]" % pad], []
            for k, a in enumerate(au):
                cmd += ["-i", a["src"]]
                ms = int(max(0, a["start"]) * 1000)
                sp = float(a["sp"])
                vol = ("volume='%s':eval=frame" % a["vx"]) if a.get("vx") else ("volume=%s" % a["vol"])
                fc.append("[%d:a]atrim=start=%s:duration=%s,asetpts=PTS-STARTPTS%s,adelay=%d|%d,%s[a%d]"
                          % (k + 1, a["in"], (a["end"] - a["start"]) * sp, atempo(sp), ms, ms, vol, k))
                labs.append("[a%d]" % k)
            fc.append("".join(labs) + ("amix=inputs=%d:normalize=0[aout]" % len(au) if len(au) > 1 else "anull[aout]"))
            cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "[aout]"] + enc + \
                   ["-c:a", "aac", "-b:a", "192k", "-shortest", self.out]
            r = run(cmd)
            if r.returncode != 0:
                note = "noaudio"
        if r is None or r.returncode != 0:
            r = run(base + ["-vf", pad] + enc + [self.out])
        shutil.rmtree(self.tmp, ignore_errors=True)
        return note if r.returncode == 0 else r.stderr.decode(errors="ignore")[-300:]

    # ---- المشاريع
    def save_project(self, text):
        r = webview.windows[0].create_file_dialog(self._dlg("SAVE"), save_filename="project.montage")
        if not r:
            return False
        path = r if isinstance(r, str) else r[0]
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return True

    def open_project(self):
        r = webview.windows[0].create_file_dialog(self._dlg("OPEN"))
        if not r:
            return None
        with open(r[0], encoding="utf-8") as f:
            return f.read()


if __name__ == "__main__":
    PORT = start_server()
    webview.create_window("مونتاج", "http://127.0.0.1:%d/" % PORT, js_api=Api(), width=1280, height=820, min_size=(900, 640))
    webview.start()
