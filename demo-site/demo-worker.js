import { loadPyodide } from "./runtime/pyodide.mjs";

const runtime = new URL("./runtime/", self.location.href).href;

async function loadFile(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`Unable to load ${path}: ${response.status}`);
  return new Uint8Array(await response.arrayBuffer());
}

async function start() {
  const python = await loadPyodide({ indexURL: runtime });
  const sourcesUrl = new URL("./demo-python.zip", self.location.href);
  sourcesUrl.search = new URL(self.location.href).search;
  const [sources, targets, dotenv] = await Promise.all([
    loadFile(sourcesUrl),
    loadFile("./targets.example.yaml"),
    loadFile("./runtime/python-dotenv.zip"),
  ]);
  // Requests brings several wheels. Load it separately to fit a local preview server's request queue.
  await python.loadPackage("requests");
  await python.loadPackage(["pyyaml", "tzdata"]);
  python.FS.mkdir("/balance-demo");
  python.FS.writeFile("/balance-demo/targets.example.yaml", targets);
  python.unpackArchive(sources, "zip", { extractDir: "/balance-demo" });
  python.unpackArchive(dotenv, "zip", { extractDir: "/balance-demo" });
  return python.runPython(`
import sys
sys.path.insert(0, "/balance-demo")
from browser_demo import handle
handle
`);
}

const ready = start();
ready.then(() => postMessage({ ready: true }), error => {
  console.error(error);
  postMessage({ fatal: true });
});

self.onmessage = async ({ data }) => {
  try {
    const handle = await ready;
    const [status, body] = JSON.parse(handle(data.method, data.path, data.headers, data.body));
    postMessage({ id: data.id, status, body });
  } catch (error) {
    console.error(error);
    postMessage({ id: data.id, status: 503, body: JSON.stringify({ error: "데모 요청을 처리하지 못했습니다." }) });
  }
};
