// Tests for the Express gateway (backend/server.ts): GET /health and POST /api/clean.
//
// Each test run starts the real server.ts with tsx on a free port. A small fake
// "Python API" stands in for FastAPI, so no ML model is needed. Gemini is never
// called: GEMINI_API_KEY is left empty.
//
// Run with: npm test  (from backend/)

import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const backendDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

async function startGateway(env) {
  const port = await freePort();
  const tsx = path.join(backendDir, "node_modules", ".bin", "tsx");
  const child = spawn(tsx, ["server.ts"], {
    cwd: backendDir,
    env: { ...process.env, NODE_ENV: "test", GEMINI_API_KEY: "", PORT: String(port), ...env },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let output = "";
  child.stdout.on("data", (d) => (output += d));
  child.stderr.on("data", (d) => (output += d));

  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 100; i++) {
    try {
      const res = await fetch(`${base}/health`);
      if (res.ok) return { base, child };
    } catch {
      // not listening yet
    }
    await new Promise((r) => setTimeout(r, 100));
  }
  child.kill();
  throw new Error(`server.ts did not start:\n${output}`);
}

function stopGateway(gw) {
  return new Promise((resolve) => {
    if (!gw || gw.child.exitCode !== null) return resolve();
    gw.child.once("exit", resolve);
    gw.child.kill();
  });
}

const postClean = (base, body) =>
  fetch(`${base}/api/clean`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

// --- Fake FastAPI service -------------------------------------------------

const pythonCalls = [];
const pythonReply = {
  segments: [{ id: "seg_1", text: "Hello.", isNoise: false, score: 0.9, type: "signal", reason: "ok" }],
  cleanedText: "Hello.",
  metrics: { totalSegments: 1, noiseRemoved: 0, contentRetained: 1, cleaningRatio: 0 },
};
const fakePython = http.createServer((req, res) => {
  let body = "";
  req.on("data", (c) => (body += c));
  req.on("end", () => {
    pythonCalls.push({ method: req.method, url: req.url, body: JSON.parse(body || "{}") });
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify(pythonReply));
  });
});

let withPython; // gateway wired to the fake Python API
let withoutPython; // gateway pointed at a port where nothing listens

before(async () => {
  await new Promise((r) => fakePython.listen(0, "127.0.0.1", r));
  const pyUrl = `http://127.0.0.1:${fakePython.address().port}`;
  const deadUrl = `http://127.0.0.1:${await freePort()}`;
  withPython = await startGateway({ PYTHON_API_URL: pyUrl });
  withoutPython = await startGateway({ PYTHON_API_URL: deadUrl });
});

after(async () => {
  await stopGateway(withPython);
  await stopGateway(withoutPython);
  await new Promise((r) => fakePython.close(r));
});

// --- Tests -------------------------------------------------------------------

test("GET /health answers ok", async () => {
  const res = await fetch(`${withPython.base}/health`);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { status: "ok", service: "noisecleaner-backend" });
});

test("POST /api/clean rejects a missing or non-string text with 400", async () => {
  for (const body of [{}, { text: "" }, { text: 42 }]) {
    const res = await postClean(withPython.base, body);
    assert.equal(res.status, 400, JSON.stringify(body));
    assert.equal((await res.json()).error, "Missing or invalid input text.");
  }
});

test("POST /api/clean forwards svm and lr requests to the Python API unchanged", async () => {
  for (const model of ["svm", "lr"]) {
    pythonCalls.length = 0;
    const res = await postClean(withPython.base, { text: "Hello.", model });
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), pythonReply);
    assert.equal(pythonCalls.length, 1);
    assert.equal(pythonCalls[0].method, "POST");
    assert.equal(pythonCalls[0].url, "/predict");
    assert.deepEqual(pythonCalls[0].body, { text: "Hello.", model });
  }
});

test("POST /api/clean defaults to the svm model", async () => {
  pythonCalls.length = 0;
  await postClean(withPython.base, { text: "Hello." });
  assert.equal(pythonCalls[0].body.model, "svm");
});

test("POST /api/clean falls back to the heuristic when the Python API is down", async () => {
  const text = [
    "<nav>Menu</nav>",
    "Machine learning is transforming how we process natural language text.",
    "Copyright 2026. All rights reserved.",
  ].join("\n");
  for (const model of ["svm", "lr"]) {
    const res = await postClean(withoutPython.base, { text, model });
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.match(body.warning, /fell back to heuristic/);
    assert.deepEqual(
      body.segments.map((s) => s.isNoise),
      [true, false, true],
      `${model} heuristic labels`,
    );
    assert.equal(body.cleanedText, "Machine learning is transforming how we process natural language text.");
    assert.deepEqual(body.metrics, {
      totalSegments: 3,
      noiseRemoved: 2,
      contentRetained: 1,
      cleaningRatio: 66.7,
    });
  }
});

test("POST /api/clean with gemini and no GEMINI_API_KEY answers 503", async () => {
  const res = await postClean(withPython.base, { text: "Hello.", model: "gemini" });
  assert.equal(res.status, 503);
  const body = await res.json();
  assert.equal(body.error, "GEMINI_API_KEY is not configured.");
  assert.equal(body.fallback, true);
});

test("CORS preflight answers 204", async () => {
  const res = await fetch(`${withPython.base}/api/clean`, { method: "OPTIONS" });
  assert.equal(res.status, 204);
  assert.ok(res.headers.get("access-control-allow-origin"));
});
