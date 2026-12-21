"""Build a static, browser-only copy of the existing demo."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import re
import shutil
import tarfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

DEMO = Path(__file__).resolve().parent
ROOT = DEMO.parent
PACKAGE = ROOT / "src" / "kis_rebalancer"
PYODIDE = "314.0.8"
PYODIDE_SHA512 = "74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ=="
DOTENV = "https://files.pythonhosted.org/packages/14/1b/a298b06749107c305e1fe0f814c6c74aea7b2f1e10989cb30f544a1b3253/python_dotenv-1.2.1-py3-none-any.whl"
DOTENV_SHA256 = "b81ee9561e9ca4004139c6cbba3a238c32b03e4894671e181b671e8cb8425d61"
RUNTIME_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "pyodide-lock.json", "python_stdlib.zip")
DEMO_BANNER = """    <div class="callout" style="display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px 14px">
      <span id="browser-demo-status" role="status">공개 데모 · 가상 계좌를 불러오고 있습니다. 첫 접속은 조금 걸릴 수 있습니다.</span>
      <div style="display:flex; flex-wrap:wrap; gap:8px">
        <a id="browser-demo-setup-link" class="btn small" href="?setup=1#home">최초 계좌 연결 체험</a>
        <a id="browser-demo-reconnect-link" class="btn small" href="?reconnect=1#us">API 키 재연결 체험</a>
        <button id="browser-demo-invalidate-key" class="btn small" type="button" hidden>기존 가상 키 무효화</button>
      </div>
      <noscript>이 데모를 실행하려면 JavaScript를 켜 주세요.</noscript>
    </div>"""
RESET_BUTTON = '      <button id="browser-demo-reset" class="btn small" type="button" disabled>데모 초기화</button>'
RESET_DIALOG = """  <dialog id="browser-demo-reset-dialog" aria-labelledby="demo-reset-title" aria-describedby="demo-reset-summary">
    <div class="modal">
      <h2 id="demo-reset-title">데모 초기화</h2>
      <p id="demo-reset-summary">이 탭의 가상 잔고를 처음 상태로 되돌리고 모의 주문·체결 기록을 지웁니다.</p>
      <div role="radiogroup" aria-label="초기화 범위" style="display: grid; gap: 8px;">
        <label class="callout">
          <input id="demo-reset-trades" type="radio" name="demo-reset-scope" value="trades" checked autofocus>
          <b>잔고·주문 내역만 초기화</b><br>저장한 목표 비중과 현금 설정을 계속 사용합니다.
        </label>
        <label class="callout">
          <input id="demo-reset-defaults" type="radio" name="demo-reset-scope" value="defaults">
          <b>목표 비중·현금 설정도 초기화</b><br>저장한 목표 비중, 현금 사용 방식, 총매수 한도도 기본값으로 돌립니다.
        </label>
      </div>
      <p id="demo-reset-error" class="callout danger" role="alert" hidden></p>
      <div class="modal-actions">
        <button id="demo-reset-cancel" class="btn" type="button">취소</button>
        <button id="demo-reset-apply" class="btn primary" type="button">초기화</button>
      </div>
    </div>
  </dialog>
"""
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; worker-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'"
)


def download(url: str) -> bytes:
    with urlopen(url, timeout=45) as response:
        return response.read()


def write_verified(path: Path, url: str, digest: str) -> None:
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
        return
    content = download(url)
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError(f"Checksum mismatch: {url}")
    path.write_bytes(content)


def build_runtime(output: Path) -> None:
    output.mkdir(exist_ok=True)
    core = download(f"https://registry.npmjs.org/pyodide/-/pyodide-{PYODIDE}.tgz")
    if base64.b64encode(hashlib.sha512(core).digest()).decode() != PYODIDE_SHA512:
        raise ValueError("Pyodide checksum mismatch")
    with tarfile.open(fileobj=io.BytesIO(core), mode="r:gz") as archive:
        for name in RUNTIME_FILES:
            with archive.extractfile(f"package/{name}") as source:
                (output / name).write_bytes(source.read())
    packages = json.loads((output / "pyodide-lock.json").read_bytes())["packages"]
    required = set()
    work = ["requests", "pyyaml", "tzdata"]
    while work:
        package = work.pop()
        if package not in required:
            required.add(package)
            work.extend(packages[package]["depends"])
    cdn = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE}/full/"
    assets = []
    for package in sorted(required):
        entry = packages[package]
        name = entry["file_name"]
        assets.append((name, cdn + name, entry["sha256"]))
    assets += [
        ("python-dotenv.zip", DOTENV, DOTENV_SHA256),
        ("LICENSE-pyodide", f"https://raw.githubusercontent.com/pyodide/pyodide/{PYODIDE}/LICENSE",
         "1f256ecad192880510e84ad60474eab7589218784b9a50bc7ceee34c2b91f1d5"),
        ("LICENSE-python", "https://raw.githubusercontent.com/python/cpython/v3.14.2/LICENSE",
         "b0e25a78cffb43f4d92de8b61ccfa1f1f98ecbc22330b54b5251e7b6ba010231"),
        ("LICENSE-emscripten", "https://raw.githubusercontent.com/emscripten-core/emscripten/5.0.3/LICENSE",
         "620a78084fc7ca97c0b5dea9abf891f3ffcadfdbf305276f099c9c4e12fc1d86"),
    ]
    with ThreadPoolExecutor(max_workers=6) as pool:
        downloads = [pool.submit(write_verified, output / name, url, digest) for name, url, digest in assets]
        for result in downloads:
            result.result()
    (output / "NOTICE.txt").write_text(
        f"Pyodide {PYODIDE} (MPL-2.0), unmodified build.\n"
        f"Source: https://github.com/pyodide/pyodide/tree/{PYODIDE}\n"
        "Python source: https://github.com/python/cpython/tree/v3.14.2\n"
        "Emscripten source: https://github.com/emscripten-core/emscripten/tree/5.0.3\n"
        "Python package notices are included in their wheel archives.\n",
        encoding="utf-8",
    )


def build(output: Path, *, site: bool = False) -> None:
    output.mkdir(parents=True, exist_ok=True)
    sources = output / "demo-python.zip"
    with ZipFile(sources, "w", compression=ZIP_DEFLATED) as archive:
        for path in sorted(PACKAGE.glob("*.py")):
            archive.write(path, path.relative_to(PACKAGE.parent))
        archive.write(DEMO / "browser_demo.py", "browser_demo.py")
    static = PACKAGE / "static"
    html = (static / "index.html").read_text(encoding="utf-8")
    asset_paths = set(re.findall(r'(?:href|src)="(/[a-z-]+\.(?:js|css))"', html))
    for asset in sorted(asset_paths):
        name = asset.removeprefix("/")
        content = (static / name).read_bytes()
        (output / name).write_bytes(content)
        version = hashlib.sha256(content).hexdigest()[:12]
        html = html.replace(f'"{asset}"', f'"./{name}?v={version}"')
    html = html.replace('<title>Rebalance Kit · 자산 관리</title>', '<title>Rebalance Kit · 공개 데모</title>')
    demo_script = (DEMO / "browser-demo.js").read_bytes()
    worker_script = (DEMO / "demo-worker.js").read_bytes()
    demo_script_version = hashlib.sha256(demo_script + worker_script + sources.read_bytes()).hexdigest()[:12]
    html = html.replace("</head>", f'  <meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
                                  f'  <script src="./browser-demo.js?v={demo_script_version}"></script>\n</head>')
    demo_metadata = {
        "__TOKEN__": "browser-demo",
        "__AUTH_ENABLED__": "false",
        "__ACCOUNT_PROFILES__": "false",
        "__ACCOUNT_SCOPE_ID__": "",
        "__ACCOUNT_SCOPE_KIND__": "",
        "__ACCOUNT_SCOPE_NAME__": "",
        "__VISIBLE_BASE_ACCOUNTS__": "us,domestic,isa,pension,irp",
    }
    for marker, value in demo_metadata.items():
        html = html.replace(marker, value)
    html = html.replace('      <button id="logout"', RESET_BUTTON + '\n      <button id="logout"')
    main = re.search(r'<main\s+id="main-content"[^>]*>', html)
    if not main:
        raise ValueError("Dashboard main element missing")
    html = html[:main.end()] + "\n" + DEMO_BANNER + html[main.end():]
    html = html.replace("</body>", RESET_DIALOG + "</body>")
    demo_file = "demo.html" if site else "index.html"
    (output / demo_file).write_text(html, encoding="utf-8")
    if site:
        landing = (DEMO / "site" / "index.html").read_text(encoding="utf-8")
        landing_assets = (
            DEMO / "site" / "landing.css",
            DEMO / "site" / "landing.js",
            ROOT / "docs" / "screenshots" / "dashboard.png",
            ROOT / "docs" / "media" / "rebalancing-walkthrough.mp4",
            ROOT / "docs" / "media" / "rebalancing-walkthrough.vtt",
        )
        for asset in landing_assets:
            content = asset.read_bytes()
            (output / asset.name).write_bytes(content)
            version = hashlib.sha256(content).hexdigest()[:12]
            landing = landing.replace(f'/{asset.name}"', f'/{asset.name}?v={version}"')
        (output / "index.html").write_text(landing, encoding="utf-8")
    (output / ".nojekyll").touch()
    (output / "browser-demo.js").write_bytes(demo_script)
    (output / "demo-worker.js").write_bytes(worker_script)
    shutil.copyfile(ROOT / "targets.example.yaml", output / "targets.example.yaml")
    shutil.copyfile(ROOT / "LICENSE", output / "LICENSE")
    build_runtime(output / "runtime")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--site", action="store_true", help="Include the project homepage")
    args = parser.parse_args()
    build(args.output, site=args.site)
