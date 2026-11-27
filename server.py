#!/usr/bin/env python3
"""本地组队页。浏览器不能直接跨站请求 L 服，所以由这里转发角色查询和外观图。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import io
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from PIL import Image

ROOT = os.path.dirname(os.path.abspath(__file__))
INDEX = os.path.join(ROOT, "index.html")
CACHE = os.path.join(ROOT, "cache", "avatars")
ORIGIN = "https://legends.ml"
UA = "Mozilla/5.0 (online-team; local preview)"
HOST = "127.0.0.1"
PORT = 55921


def clean_name(raw):
    """去掉首尾空白，并拒绝能逃出角色名的字符。"""
    name = (raw or "").strip()
    if not name or len(name) > 16:
        return ""
    if any(ch in name for ch in "/\\?#&"):
        return ""
    return name


def fetch(url):
    """用浏览器标识请求 L 服，避免被当成脚本挡掉。"""
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.status, response.read()


def scale2x(image):
    """用 Scale2x 把像素图放大一倍，斜边会补一圈而不是直接拉成模糊块。"""
    image = image.convert("RGBA")
    width, height = image.size
    src = image.load()
    out = Image.new("RGBA", (width * 2, height * 2))
    dst = out.load()
    for y in range(height):
        for x in range(width):
            color = src[x, y]
            up = src[x, y - 1] if y > 0 else color
            left = src[x - 1, y] if x > 0 else color
            right = src[x + 1, y] if x + 1 < width else color
            down = src[x, y + 1] if y + 1 < height else color
            if up != down and left != right:
                top_left = left if left == up else color
                top_right = right if up == right else color
                bottom_left = left if left == down else color
                bottom_right = right if down == right else color
            else:
                top_left = top_right = bottom_left = bottom_right = color
            dst[x * 2, y * 2] = top_left
            dst[x * 2 + 1, y * 2] = top_right
            dst[x * 2, y * 2 + 1] = bottom_left
            dst[x * 2 + 1, y * 2 + 1] = bottom_right
    return out


def enhance_avatar(raw):
    """裁掉透明边，再用 Scale2x 连做两次，得到 4 倍的清晰图。"""
    image = Image.open(io.BytesIO(raw)).convert("RGBA")
    box = image.getbbox()
    if not box:
        return raw
    crop = image.crop(box)
    pad = 4
    framed = Image.new("RGBA", (crop.width + pad * 2, crop.height + pad * 2), (0, 0, 0, 0))
    framed.paste(crop, (pad, pad))
    sharpened = scale2x(scale2x(framed))
    buffer = io.BytesIO()
    sharpened.save(buffer, format="PNG")
    return buffer.getvalue()


def cached_avatar(raw):
    """同一张原图只高清化一次，结果按原图内容缓存。"""
    os.makedirs(CACHE, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()[:20]
    path = os.path.join(CACHE, digest + ".png")
    if os.path.isfile(path):
        with open(path, "rb") as handle:
            return handle.read()
    enhanced = enhance_avatar(raw)
    temp = path + ".tmp"
    with open(temp, "wb") as handle:
        handle.write(enhanced)
    os.replace(temp, path)
    return enhanced


class Handler(BaseHTTPRequestHandler):
    def end_headers(self):
        """file:// 页面的来源是 null，查询和 404 都要带上跨源头，浏览器才读得到结果。"""
        origin = self.headers.get("Origin")
        if origin in (None, "null") or (origin or "").startswith("http://127.0.0.1"):
            self.send_header("Access-Control-Allow-Origin", origin or "*")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/character":
            self.serve_character(parsed)
            return
        if parsed.path == "/api/avatar":
            self.serve_avatar(parsed)
            return
        if parsed.path in ("/", "/index.html"):
            self.serve_index()
            return
        self.send_error(404)

    def serve_index(self):
        with open(INDEX, "rb") as handle:
            body = handle.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def serve_character(self, parsed):
        query = urllib.parse.parse_qs(parsed.query)
        name = clean_name((query.get("name") or [""])[0])
        if not name:
            self.send_json(400, {"error": "bad_name"})
            return
        url = ORIGIN + "/api/character?name=" + urllib.parse.quote(name)
        try:
            status, body = fetch(url)
        except Exception:
            self.send_json(502, {"error": "upstream"})
            return
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            self.send_json(502, {"error": "upstream"})
            return
        if status != 200 or not data.get("name") or not data.get("job"):
            self.send_json(404, {"error": "not_found"})
            return
        self.send_json(200, {
            "name": data.get("name"),
            "job": data.get("job"),
            "level": data.get("level"),
            "guild": data.get("guild") or "",
        })

    def serve_avatar(self, parsed):
        query = urllib.parse.parse_qs(parsed.query)
        name = clean_name((query.get("name") or [""])[0])
        if not name:
            self.send_error(400)
            return
        url = ORIGIN + "/avatar/" + urllib.parse.quote(name) + ".png"
        try:
            status, body = fetch(url)
        except urllib.error.HTTPError as err:
            self.send_error(err.code)
            return
        except Exception:
            self.send_error(502)
            return
        if status != 200 or not body.startswith(b"\x89PNG"):
            self.send_error(404)
            return
        try:
            body = cached_avatar(body)
        except Exception:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
