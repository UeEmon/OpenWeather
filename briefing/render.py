"""Headless Chromium draws each frame of the Cesium player; ffmpeg encodes MP4."""
import math
import os
import subprocess

WIDTH, HEIGHT = 1280, 720
CHROMIUM_ARGS = ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--no-sandbox']


def render_video(base_url, job_id, duration, wav_path, out_path, fps=10, log=lambda *_: None):
    from playwright.sync_api import sync_playwright
    frames = math.ceil(duration * fps)
    cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'image2pipe', '-framerate', str(fps), '-c:v', 'mjpeg', '-i', 'pipe:0',
           '-i', str(wav_path), '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23', '-pix_fmt', 'yuv420p',
           '-c:a', 'aac', '-b:a', '128k', '-shortest', '-movflags', '+faststart', str(out_path)]
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(args=CHROMIUM_ARGS, executable_path=os.environ.get('CHROMIUM_PATH') or None)
        try:
            page = browser.new_page(viewport={'width': WIDTH, 'height': HEIGHT}, device_scale_factor=1)
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(f'{base_url}/render/index.html?job={job_id}', wait_until='load', timeout=60000)
            page.evaluate('window.briefing.ready')
            if errors:
                raise RuntimeError('描画ページのエラー: ' + errors[0][:300])
            encoder = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                key, image = None, None
                for n in range(frames):
                    new_key = page.evaluate('t => window.briefing.seek(t)', n / fps)
                    if new_key is None or new_key != key or image is None:
                        image = page.screenshot(type='jpeg', quality=88)
                    key = new_key
                    encoder.stdin.write(image)
                    if n % (fps * 5) == 0:
                        log(n, frames)
                encoder.stdin.close()
                stderr = encoder.stderr.read()
                if encoder.wait(timeout=600):
                    raise RuntimeError('ffmpeg失敗: ' + stderr.decode(errors='replace')[-300:])
            finally:
                if encoder.poll() is None:
                    encoder.kill()
        finally:
            browser.close()
    if errors:
        raise RuntimeError('描画ページのエラー: ' + errors[0][:300])
