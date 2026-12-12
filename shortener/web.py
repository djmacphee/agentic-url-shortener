"""The browser page for shortening a URL: a menu, a URL box and the short link shown below it."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

web_router = APIRouter()

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>URL Shortener</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; color: #1d2330; background: #f6f7f9; }
  nav { display: flex; gap: 1.25rem; padding: .9rem 1.5rem; background: #1d2330; }
  nav a { color: #cfd6e4; text-decoration: none; }
  nav a.active { color: #fff; font-weight: 600; }
  main { max-width: 40rem; margin: 3rem auto; padding: 0 1.5rem; }
  form { display: flex; gap: .5rem; }
  input { flex: 1; padding: .6rem .75rem; font-size: 1rem; border: 1px solid #b8c0cf;
          border-radius: 6px; }
  button { padding: .6rem 1rem; font-size: 1rem; border: 0; border-radius: 6px;
           background: #2f6fed; color: #fff; cursor: pointer; }
  #result { margin-top: 1.5rem; padding: 1rem; background: #fff; border-radius: 6px;
            border: 1px solid #dde2ec; }
  #result[hidden] { display: none; }
  #result.error { border-color: #d64545; color: #a12828; }
  #short { font-size: 1.15rem; font-weight: 600; word-break: break-all; }
</style>
</head>
<body>
<nav>
  <a href="/" class="active">Shorten</a>
  <a href="/docs">API docs</a>
</nav>
<main>
  <h1>Shorten a URL</h1>
  <form id="form">
    <input id="url" type="url" required placeholder="https://example.com/a/long/address"
           aria-label="URL to shorten" autofocus>
    <button type="submit">Shorten</button>
  </form>
  <div id="result" hidden aria-live="polite">
    <div id="message"></div>
    <a id="short" hidden></a>
    <button id="copy" type="button" hidden>Copy</button>
  </div>
</main>
<script>
  const form = document.getElementById("form"), box = document.getElementById("url");
  const result = document.getElementById("result"), message = document.getElementById("message");
  const short = document.getElementById("short"), copy = document.getElementById("copy");
  function show(text, isError) {
    result.hidden = false;
    result.classList.toggle("error", isError);
    message.textContent = text;
    short.hidden = copy.hidden = true;
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const resp = await fetch("/links", {method: "POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify({url: box.value})});
      const body = await resp.json();
      if (!resp.ok) {
        const detail = Array.isArray(body.detail) ? body.detail.map((d) => d.msg).join("; ")
                                                  : body.detail;
        show(detail || "Request failed (" + resp.status + ")", true);
        return;
      }
      show("Your short link:", false);
      short.textContent = short.href = body.short_url;
      short.hidden = copy.hidden = false;
    } catch (err) {
      show("Could not reach the service.", true);
    }
  });
  copy.addEventListener("click", async () => {
    await navigator.clipboard.writeText(short.href);
    copy.textContent = "Copied";
    setTimeout(() => { copy.textContent = "Copy"; }, 1500);
  });
</script>
</body>
</html>
"""


@web_router.get("/", response_class=HTMLResponse, include_in_schema=False)
def home() -> HTMLResponse:
    """Serve the page where a person pastes a URL and gets the short link.

    The page calls `POST /links` from the browser, so it adds no logic of its own and the API's
    validation and rate limit apply unchanged.

    Returns:
        The HTML page.
    """
    return HTMLResponse(PAGE)
