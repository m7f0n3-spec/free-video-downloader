import base64
import json
import os
import queue
import random
import re
import shutil
import subprocess
import threading
import time
import zipfile
from botocore.config import Config
import boto3
from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from flask_limiter import Limiter
import requests
import yt_dlp

app = Flask(__name__)

ADMIN_SECRET_KEY = os.getenv('ADMIN_SECRET_KEY', 'mysecret123')
BANNED_IPS = (
    set(os.getenv('BANNED_IPS', '').split(','))
    if os.getenv('BANNED_IPS')
    else set()
)

# بەتاڵکردنەوەی پڕۆکسی بە شێوەی خۆکار ئەگەر پێویست نەبێت یان دابینکردنی لە ڕێگەی Env
WEB_PROXY = ''
PROXY_URL = os.getenv('PROXY_URL', WEB_PROXY)
PROXY_LIST_ENV = os.getenv('PROXY_LIST')
PROXIES = (
    [p.strip() for p in PROXY_LIST_ENV.split(',')]
    if PROXY_LIST_ENV
    else ([PROXY_URL] if PROXY_URL else [])
)

PROXIES = (
    [p.strip() for p in PROXY_LIST_ENV.split(',')]
    if PROXY_LIST_ENV
    else ([PROXY_URL] if PROXY_URL else [])
)

from proxy_manager import ProxyManager

proxy_manager = ProxyManager(PROXIES)


def background_proxy_checker(interval_seconds=600):
  while True:
    if proxy_manager.all_proxies:
      proxy_manager.refresh_working_proxies()
    time.sleep(interval_seconds)


if PROXIES:
  threading.Thread(
      target=background_proxy_checker, args=(600,), daemon=True
  ).start()

def get_random_proxy():
  return random.choice(PROXIES) if PROXIES else None


def get_client_ip():
  cf_ip = request.headers.get('CF-Connecting-IP')
  if cf_ip:
    return cf_ip.strip()
  forwarded_for = request.headers.get('X-Forwarded-For')
  if forwarded_for:
    return forwarded_for.split(',')[0].strip()
  return request.remote_addr or '127.0.0.1'


limiter = Limiter(
    get_client_ip,
    app=app,
    default_limits=['200 per day', '50 per hour'],
    storage_uri='memory://',
)

visitor_logs = []
download_history = []  # مێژووی داگرتنەکان


@app.before_request
def check_banned_ip_and_log():
  ip = get_client_ip()
  if ip in BANNED_IPS:
    return jsonify({'error': 'Access denied. Your IP is blocked.'}), 403

  path = request.path
  if not path.startswith('/static') and not path.startswith('/admin'):
    visitor_logs.append({
        'ip': ip,
        'path': path,
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
    })
    if len(visitor_logs) > 500:
      visitor_logs.pop(0)


@app.after_request
def add_security_headers(response):
  response.headers['X-Content-Type-Options'] = 'nosniff'
  response.headers['X-Frame-Options'] = 'SAMEORIGIN'
  response.headers['X-XSS-Protection'] = '1; mode=block'
  response.headers['Strict-Transport-Security'] = (
      'max-age=31536000; includeSubDomains'
  )
  return response


R2_ACCOUNT_ID = os.getenv('R2_ACCOUNT_ID')
R2_ACCESS_KEY_ID = os.getenv('R2_ACCESS_KEY_ID')
R2_SECRET_ACCESS_KEY = os.getenv('R2_SECRET_ACCESS_KEY')
R2_BUCKET_NAME = (
    os.getenv('R2_BUCKET_NAME', 'my-media-downloader').strip().strip('/')
)

PO_TOKEN = os.getenv('PO_TOKEN')
YOUTUBE_COOKIES_BASE64 = os.getenv('YOUTUBE_COOKIES_BASE64')
COOKIES_CONTENT = os.getenv('COOKIES_CONTENT')

DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), 'downloads')
if not os.path.exists(DOWNLOAD_DIR):
  os.makedirs(DOWNLOAD_DIR)


def auto_cleanup_downloads_folder():
  while True:
    try:
      now = time.time()
      max_age_seconds = 10 * 60
      if os.path.exists(DOWNLOAD_DIR):
        for filename in os.listdir(DOWNLOAD_DIR):
          file_path = os.path.join(DOWNLOAD_DIR, filename)
          if os.path.isfile(file_path):
            if now - os.path.getmtime(file_path) > max_age_seconds:
              os.remove(file_path)
          elif os.path.isdir(file_path):
            if now - os.path.getmtime(file_path) > max_age_seconds:
              shutil.rmtree(file_path, ignore_errors=True)
    except Exception as e:
      print(f'[Cleanup Error]: {e}')
    time.sleep(900)


cleanup_thread = threading.Thread(
    target=auto_cleanup_downloads_folder, daemon=True
)
cleanup_thread.start()

s3_client = None
if R2_ACCOUNT_ID and R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY:
  s3_client = boto3.client(
      's3',
      endpoint_url=f'https://{R2_ACCOUNT_ID}.r2.cloudflarestorage.com',
      aws_access_key_id=R2_ACCESS_KEY_ID,
      aws_secret_access_key=R2_SECRET_ACCESS_KEY,
      config=Config(signature_version='s3v4'),
      region_name='auto',
  )


def sanitize_filename(title, max_length=60):
  clean_title = re.sub(r'[^\w\s-]', '', title)
  clean_title = re.sub(r'\s+', '_', clean_title).strip('_')
  if len(clean_title) > max_length:
    clean_title = clean_title[:max_length].rstrip('_')
  return clean_title if clean_title else 'video'


def parse_time_to_seconds(time_str):
  if not time_str:
    return None
  time_str = str(time_str).strip()
  try:
    if '.' in time_str or time_str.replace('.', '', 1).isdigit():
      return float(time_str)

    parts = time_str.split(':')
    parts = [float(p) for p in parts]

    if len(parts) == 3:
      return parts[0] * 3600 + parts[1] * 60 + parts[2]
    elif len(parts) == 2:
      return parts[0] * 60 + parts[1]
  except Exception as e:
    print(f'Time Parse Error: {e}')
  return None


COOKIE_PATH = os.path.join(os.path.dirname(__file__), 'cookies.txt')

if COOKIES_CONTENT:
  try:
    cleaned_cookies = COOKIES_CONTENT.replace("\\n", "\n").strip()
    with open(COOKIE_PATH, "w", encoding="utf-8") as f:
      f.write(cleaned_cookies + "\n")
  except Exception as e:
    print(f"Failed to write COOKIES_CONTENT: {e}")
elif YOUTUBE_COOKIES_BASE64:
  try:
    decoded_cookies = base64.b64decode(YOUTUBE_COOKIES_BASE64).decode('utf-8')
    with open(COOKIE_PATH, 'w', encoding='utf-8') as f:
      f.write(decoded_cookies)
  except Exception as e:
    print(f'Failed to load cookies: {e}')


PO_TOKEN_CACHE = {
    "token": None,
    "visitor_data": None,
    "expires_at": 0,
}
PO_TOKEN_LOCK = threading.Lock()


def fetch_po_token(force_refresh=False):
  if PO_TOKEN:
    return {"token": PO_TOKEN, "visitor_data": None}

  now = time.time()
  with PO_TOKEN_LOCK:
    if (
        not force_refresh
        and PO_TOKEN_CACHE["token"]
        and now < PO_TOKEN_CACHE["expires_at"]
    ):
      return {
          "token": PO_TOKEN_CACHE["token"],
          "visitor_data": PO_TOKEN_CACHE["visitor_data"],
      }

    try:
      js_script = os.path.join(os.path.dirname(__file__), "generate-token.js")
      if os.path.exists(js_script) and shutil.which("node"):
        res = subprocess.run(
            ["node", js_script],
            capture_output=True,
            text=True,
            timeout=28,
        )
        if res.returncode == 0 and res.stdout.strip():
          data = json.loads(res.stdout.strip().splitlines()[-1])
          token = data.get("poToken")
          visitor_data = data.get("visitorData")
          if token:
            PO_TOKEN_CACHE["token"] = token
            PO_TOKEN_CACHE["visitor_data"] = visitor_data
            PO_TOKEN_CACHE["expires_at"] = now + (2 * 3600)
            return {"token": token, "visitor_data": visitor_data}
        elif res.stderr:
          print(f"[PO Token Warning]: {res.stderr.strip()}")
    except Exception as e:
      print(f"[PO Token Error]: {e}")

  return {
      "token": PO_TOKEN_CACHE.get("token"),
      "visitor_data": PO_TOKEN_CACHE.get("visitor_data"),
  }


def is_youtube_url(url):
  if not url:
    return False
  u = url.lower()
  return any(k in u for k in ("youtube.com", "youtu.be", "shorts"))


def has_valid_cookies():
  return os.path.exists(COOKIE_PATH) and os.path.getsize(COOKIE_PATH) > 20


def get_base_ydl_opts(url=None, proxy=None, use_cookies=True, clients=None):
  is_yt = is_youtube_url(url)

  yt_extractor_args = {
      "youtube": {
          "player_client": clients or ["web_safari", "mweb", "android"],
      },
      "tiktok": {
          "app_version": "35.1.1",
          "manifest_app_version": "35.1.1",
          "download_host": "v16-webapp-prime.tiktok.com",
      },
  }

  if is_yt:
    po_data = fetch_po_token() or {}
    if po_data.get("token"):
      yt_extractor_args["youtube"]["po_token"] = [po_data["token"]]
    if po_data.get("visitor_data"):
      yt_extractor_args["youtube"]["visitor_data"] = [po_data["visitor_data"]]

  opts = {
      "quiet": True,
      "no_warnings": True,
      "nocheckcertificate": True,
      "geo_bypass": True,
      "extractor_args": yt_extractor_args,
      "js_runtimes": {"node": {}},
      "remote_components": ["ejs:github"],
      "concurrent_fragment_downloads": 4,
      "retries": 4,
      "fragment_retries": 4,
      "socket_timeout": 15,
      "http_headers": {
          "User-Agent": (
              "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0.0.0 Safari/537.36"
          ),
          "Accept-Language": "en-US,en;q=0.9",
      },
  }

  if use_cookies and has_valid_cookies():
    opts["cookiefile"] = COOKIE_PATH

  selected_proxy = proxy if proxy is not None else proxy_manager.get_next_proxy()
  if selected_proxy:
    opts["proxy"] = selected_proxy

  return opts

def extract_youtube_with_fallback(url, extra_opts=None, max_attempts=3):
  extra_opts = extra_opts or {}
  last_err = None

  # پلانەکان بە ڕیز: (use_cookies, clients)
  plans = [
      (True, ["web_safari", "mweb", "android"]),
      (False, ["mweb", "ios", "android"]),
      (True, ["tv_embedded", "web"]),
  ]

  candidate_proxies = []
  if proxy_manager.all_proxies:
    first_proxy = proxy_manager.get_next_proxy()
    if first_proxy:
      candidate_proxies.append(first_proxy)
    for p in proxy_manager.working_proxies:
      if p not in candidate_proxies:
        candidate_proxies.append(p)
  if not candidate_proxies:
    candidate_proxies = [None]

  attempts = 0
  for proxy in candidate_proxies:
    for use_cookies, clients in plans:
      attempts += 1
      if attempts > max_attempts:
        break

      opts = get_base_ydl_opts(
          url=url,
          proxy=proxy,
          use_cookies=use_cookies,
          clients=clients,
      )
      opts.update(extra_opts)

      try:
        with yt_dlp.YoutubeDL(opts) as ydl:
          return ydl.extract_info(
              url, download=not extra_opts.get("skip_download", False)
          )
      except Exception as e:
        last_err = e
        err_msg = str(e).lower()
        if proxy and any(
            k in err_msg
            for k in (
                "proxy",
                "tunnel",
                "timed out",
                "connection",
                "429",
                "bot",
            )
        ):
          proxy_manager.mark_bad(proxy)

  raise last_err if last_err else Exception("Failed to extract media info")

progress_queues = {}


@app.route('/')
def index():
  return render_template('index.html')


@app.route('/youtube')
def youtube():
  return render_template('youtube.html')


@app.route('/facebook')
def facebook():
  return render_template('facebook.html')


@app.route('/instagram')
def instagram():
  return render_template('instagram.html')


@app.route('/tiktok')
def tiktok():
  return render_template('tiktok.html')


@app.route('/downloads/<path:filename>')
def serve_downloaded_file(filename):
  file_path = os.path.join(DOWNLOAD_DIR, filename)
  response = send_from_directory(
      DOWNLOAD_DIR, filename, as_attachment=True, download_name=filename
  )

  @response.call_on_close
  def cleanup_after_send():
    try:
      if os.path.exists(file_path):
        os.remove(file_path)
    except Exception as e:
      print(f'[File Delete Error]: {e}')

  return response


@app.route('/history', methods=['GET'])
def get_download_history():
  return jsonify(download_history[-20:])


@app.route('/progress/<task_id>')
def progress_stream(task_id):
  def event_stream():
    q = progress_queues.get(task_id)
    if not q:
      yield f"data: {json.dumps({'percent': 100, 'status': 'done'})}\n\n"
      return

    while True:
      try:
        data = q.get(timeout=30)
        yield f'data: {json.dumps(data)}\n\n'
        if data.get('status') in ['completed', 'error']:
          break
      except queue.Empty:
        yield f"data: {json.dumps({'percent': 0, 'status': 'keep-alive'})}\n\n"

  return Response(event_stream(), mimetype='text/event-stream')


@app.route('/get-info', methods=['POST'])
@limiter.limit('30 per minute')
def get_video_info():
  data = request.json or {}
  url = data.get('url')
  if not url:
    return jsonify({'error': 'URL is required'}), 400

  try:
    if is_youtube_url(url):
      try:
        info = extract_youtube_with_fallback(
            url, extra_opts=ydl_opts, max_attempts=3
        )
      except Exception as fmt_err:
        err_l = str(fmt_err).lower()
        if 'requested format is not available' in err_l or 'format' in err_l:
          fallback_opts = dict(ydl_opts)
          fallback_opts['format'] = 'best/b'
          fallback_opts.pop('merge_output_format', None)
          info = extract_youtube_with_fallback(
              url, extra_opts=fallback_opts, max_attempts=3
          )
        else:
          raise
    else:
      with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)

      is_playlist = 'entries' in info
      duration = info.get('duration', 0) or 0
      playlist_count = len(info['entries']) if is_playlist else 0

      thumbnail_url = info.get('thumbnail', '')
      if not thumbnail_url and 'thumbnails' in info and info['thumbnails']:
        thumbnail_url = info['thumbnails'][-1].get('url', '')

      if not thumbnail_url and 'id' in info:
        thumbnail_url = f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg"

      formats = []
      if not is_playlist and 'formats' in info:
        seen_resolutions = set()
        for f in info['formats']:
          if f.get('vcodec') != 'none' and f.get('height'):
            height = f.get('height')
            res_str = f'{height}p'
            if res_str not in seen_resolutions and height >= 144:
              seen_resolutions.add(res_str)
              formats.append({
                  'resolution': res_str,
                  'ext': f.get('ext', 'mp4'),
              })
        formats.sort(
            key=lambda x: int(x['resolution'].replace('p', '')), reverse=True
        )

      return jsonify({
          'title': info.get('title', 'Media'),
          'thumbnail': thumbnail_url,
          'is_playlist': is_playlist,
          'playlist_count': playlist_count,
          'duration': duration,
          'formats': formats,
      })
  except Exception as e:
    return jsonify({'error': str(e)}), 500


@app.route('/download', methods=['POST'])
@limiter.limit('15 per minute')
def download_video():
  data = request.json or {}
  url = data.get('url')
  format_type = data.get('format', 'best')
  start_time = data.get('start_time')
  end_time = data.get('end_time')
  task_id = data.get('task_id', str(time.time()))

  if not url:
    return jsonify({'error': 'URL is required'}), 400

  q = queue.Queue()
  progress_queues[task_id] = q

  # خێراکردنی پشکنینی کاش بە بەکارهێنانی کلیلێکی دیاریکراو نەک گەڕانی گشتی
  if s3_client and R2_BUCKET_NAME:
    try:
      # پشکنینی خێرا لە مێژووی ناوخۆیی یان گەڕانێکی کورت
      matched_history = next(
          (h for h in download_history if h.get('url') and url in h.get('url')),
          None,
      )
      if matched_history:
        cached_file = matched_history.get('filename')
        local_cached_path = os.path.join(DOWNLOAD_DIR, cached_file)
        if not os.path.exists(local_cached_path):
          try:
            s3_client.download_file(
                R2_BUCKET_NAME, cached_file, local_cached_path
            )
          except Exception:
            pass
        q.put({'percent': 100, 'status': 'completed'})
        return jsonify({'download_url': f'/downloads/{cached_file}'})
    except Exception as cache_err:
      print(f'Cache Check Error: {cache_err}')

  if not start_time and not end_time:
    try:
      check_opts = get_base_ydl_opts(url)
      check_opts['skip_download'] = True
      with yt_dlp.YoutubeDL(check_opts) as ydl:
        info_meta = ydl.extract_info(url, download=False)
        dur = info_meta.get('duration', 0) or 0
        if dur > 3600 and not 'entries' in info_meta:
          return (
              jsonify({
                  'error': (
                      'ڤیدیۆکە لە ١ کاتژمێر درێژترە و ناتوانرێت بە تەواوی'
                      ' دابەزێنرێت. دەتوانیت بە بەکارهێنانی تایبەتمەندی بڕین'
                      ' (Start/End Time) بەشێکی دابەزێنیت.'
                  )
              }),
              400,
          )
    except Exception as e:
      print(f'Duration Check Error: {e}')

  postprocessors = []

  # فۆرماتی خێرا و نەرمتر بۆ ڕێگریکردن لە کێشەی مێرج و خاوپێکان
  if format_type == 'mp3':
    format_spec = 'bestaudio/best'
    postprocessors.append({
        'key': 'FFmpegExtractAudio',
        'preferredcodec': 'mp3',
        'preferredquality': '128',
  })
  elif format_type == 'best':
    format_spec = 'bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b[ext=mp4]/b'
  else:
    height_val = format_type.replace('p', '')
    format_spec = (
        f'bv*[height<={height_val}][ext=mp4]+ba[ext=m4a]/'
        f'bv*[height<={height_val}]+ba/b[height<={height_val}]/b'
  )

  def progress_hook(d):
    if d['status'] == 'downloading':
      p = d.get('_percent_str', '0%').strip()
      p_clean = re.sub(r'\x1b\[[0-9;]*m', '', p).replace('%', '')
      try:
        percent_val = float(p_clean)
      except:
        percent_val = 0
      q.put({'percent': percent_val, 'status': 'downloading'})
    elif d['status'] == 'finished':
      q.put({'percent': 95, 'status': 'uploading'})

  task_download_dir = os.path.join(DOWNLOAD_DIR, task_id)
  os.makedirs(task_download_dir, exist_ok=True)

  ydl_opts = get_base_ydl_opts(url)
  ydl_opts.update({
      'outtmpl': os.path.join(task_download_dir, '%(title)s_%(id)s.%(ext)s'),
      'format': format_spec,
      'merge_output_format': 'mp4' if format_type != 'mp3' else None,
      'postprocessors': postprocessors,
      'progress_hooks': [progress_hook],
  })

  if start_time or end_time:
    try:
      s_val = parse_time_to_seconds(start_time) or 0.0
      e_val = parse_time_to_seconds(end_time) or 999999.0
      ydl_opts['download_ranges'] = yt_dlp.utils.download_range_func(
          None, [(s_val, e_val)]
      )
    except Exception as e:
      shutil.rmtree(task_download_dir, ignore_errors=True)
      q.put({'percent': 0, 'status': 'error', 'error': str(e)})
      return jsonify({'error': str(e)}), 500

  try:
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
      info = ydl.extract_info(url, download=True)

      is_playlist_dl = 'entries' in info
      if is_playlist_dl:
        zip_filename = f"{sanitize_filename(info.get('title', 'playlist'))}_playlist.zip"
        zip_path = os.path.join(DOWNLOAD_DIR, zip_filename)
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
          for root, dirs, files in os.walk(task_download_dir):
            for file in files:
              zipf.write(os.path.join(root, file), file)
        shutil.rmtree(task_download_dir, ignore_errors=True)
        final_file_name = zip_filename
      else:
        downloaded_files = os.listdir(task_download_dir)
        if not downloaded_files:
          raise Exception('No file downloaded')

        single_file = os.path.join(task_download_dir, downloaded_files[0])
        safe_title = sanitize_filename(info.get('title', 'video'))
        ext = 'mp3' if format_type == 'mp3' else single_file.split('.')[-1]
        final_file_name = f'{safe_title}_{info.get("id", "media")}.{ext}'
        final_file_path = os.path.join(DOWNLOAD_DIR, final_file_name)
        os.rename(single_file, final_file_path)
        shutil.rmtree(task_download_dir, ignore_errors=True)

      final_local_path = os.path.join(DOWNLOAD_DIR, final_file_name)

      # ئەپڵۆدکردنی فایلی ئەپڵۆد بۆ R2 لە پشتەوە (Background) بۆ خێراکردنی کارەکە بۆ بەکارهێنەر
      def upload_to_r2_background(local_path, file_name):
        if s3_client and R2_BUCKET_NAME:
          try:
            s3_client.upload_file(local_path, R2_BUCKET_NAME, file_name)
          except Exception as r2_err:
            print(f'R2 Upload Error: {r2_err}')

      if s3_client and R2_BUCKET_NAME:
        threading.Thread(
            target=upload_to_r2_background,
            args=(final_local_path, final_file_name),
            daemon=True,
        ).start()

      download_history.append({
          'title': info.get('title', 'Media'),
          'filename': final_file_name,
          'url': f'/downloads/{final_file_name}',
          'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
      })

      q.put({'percent': 100, 'status': 'completed'})
      return jsonify({'download_url': f'/downloads/{final_file_name}'})
  except Exception as e:
    q.put({'percent': 0, 'status': 'error', 'error': str(e)})
    return jsonify({'error': str(e)}), 500
  finally:
    if task_id in progress_queues:
      del progress_queues[task_id]


if __name__ == '__main__':
  port = int(os.environ.get('PORT', 8080))
  app.run(host='0.0.0.0', port=port, debug=False)