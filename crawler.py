"""Crawl a website with Chrome and write one CSV row per <a> link."""
import asyncio
import csv
import random
import time
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit, urlunsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

COLUMNS = [
    "source_page", "link_text", "link_url", "link_type", "status_code", "final_url", "error",
    "ttfb_ms", "dom_ready_ms", "load_ms", "element_count", "failed_elements",
    "slowest_element", "slowest_element_ms", "js_error_count", "js_errors",
]
DELIMITER = ";"
NOT_CHECKED = "not checked"

PAGE_TIMEOUT_MS = 30_000
SETTLE_MS = 500  # lets errors thrown just after the load event arrive
MAX_RETRIES = 2
MAX_BLOCKED_IN_A_ROW = 5
BLOCKED = {403, 429, 503}

# Chrome keeps only 250 resource timings by default.
INIT_JS = "performance.setResourceTimingBufferSize(10000)"

TIMINGS_JS = """() => {
    const nav = performance.getEntriesByType('navigation')[0];
    const items = performance.getEntriesByType('resource');
    const slowest = items.reduce((a, b) => (!a || b.duration > a.duration ? b : a), null);
    const ms = value => (value > 0 ? Math.round(value) : '');
    return {
        ttfb_ms: ms(nav?.responseStart),
        dom_ready_ms: ms(nav?.domContentLoadedEventEnd),
        load_ms: ms(nav?.loadEventEnd),
        element_count: items.length,
        slowest_element: slowest ? slowest.name : '',
        slowest_element_ms: slowest ? Math.round(slowest.duration) : '',
    };
}"""

LINKS_JS = """() => [...document.querySelectorAll('a[href]')]
    .filter(a => a instanceof HTMLAnchorElement)
    .map(a => [
        a.innerText.trim() || a.getAttribute('aria-label') || a.querySelector('img')?.alt
            || a.textContent.trim(),
        a.href,
    ])"""


def normalise(url):
    """Return the URL in the form used to recognise duplicates; ValueError if not http(s)."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"Not a web address: {url}")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if parts.port and parts.port != {"http": 80, "https": 443}[scheme]:
        host += f":{parts.port}"
    return urlunsplit((scheme, host, parts.path or "/", parts.query, ""))


def normalise_input(text):
    text = text.strip()
    url = text if "://" in text else "https://" + text
    if "@" in urlsplit(url).netloc:  # an e-mail address, or a login that would be silently dropped
        raise ValueError(f"Not a plain web address: {text}")
    return normalise(url)


def folder_of(path):
    """/blog and /blog/ -> /blog/, /blog/index.html -> /blog/"""
    head, _, last = path.rpartition("/")
    return head + "/" if "." in last or not last else path + "/"


def in_folder(path, folder):
    return (path + "/").startswith(folder)


def retry_after_seconds(value):
    """Read a Retry-After header (seconds or a date): 30 s if unusable, at most 120 s."""
    try:
        if value.strip().isdigit():
            seconds = int(value)
        else:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
    except (AttributeError, TypeError, ValueError):
        seconds = 30
    return min(max(seconds, 0), 120)


def clean(text, limit=300):
    return " ".join(str(text).split())[:limit]


def safe_cell(value):
    """Stop text from crawled pages from running as a formula in Excel."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


async def load_page(context, url):
    """Open one URL. Returns (CSV fields, links on the page, Retry-After header)."""
    page = await context.new_page()
    main_responses, failed, js_errors = [], [], []

    def is_main(request):
        return request.is_navigation_request() and request.frame == page.main_frame

    def on_response(response):
        if is_main(response.request):
            main_responses.append(response)
        elif response.status >= 400:
            failed.append(response.url)

    def on_request_failed(request):
        # Pages cancel their own requests all the time (video, analytics); not a failure.
        if not is_main(request) and "ERR_ABORTED" not in (request.failure or ""):
            failed.append(request.url)

    def on_console(message):
        # Missing files are counted in failed_elements, not as JS errors.
        if message.type == "error" and not message.text.startswith("Failed to load resource"):
            js_errors.append(clean(message.text))

    page.on("response", on_response)
    page.on("requestfailed", on_request_failed)
    page.on("pageerror", lambda error: js_errors.append(clean(error)))
    page.on("console", on_console)

    result, links, error, has_document = {}, [], "", True
    status, final_url, headers = "", "", {}
    try:
        try:
            await page.goto(url, wait_until="load", timeout=PAGE_TIMEOUT_MS)
            await page.wait_for_timeout(SETTLE_MS)
            await page.wait_for_load_state("load", timeout=PAGE_TIMEOUT_MS)
        except PlaywrightTimeout:
            error = f"Timeout: not fully loaded in {PAGE_TIMEOUT_MS // 1000} s"
            has_document = bool(main_responses)
        except PlaywrightError as exc:
            has_document = False
            text = exc.message
            if "Download is starting" in text or "ERR_ABORTED" in text:
                if not main_responses:
                    reply = await context.request.head(url, timeout=PAGE_TIMEOUT_MS)
                    status, final_url, headers = reply.status, reply.url, reply.headers
            elif not (main_responses and "ERR_HTTP_RESPONSE_CODE_FAILURE" in text):
                error = clean(text.splitlines()[0].removeprefix("Page.goto: "))

        if main_responses:
            last = main_responses[-1]
            status, final_url, headers = last.status, last.url, last.headers

        if has_document:
            # evaluate() has no timeout, so first prove that the page still responds.
            await page.wait_for_function("() => true", timeout=5000)
            result = await page.evaluate(TIMINGS_JS)
            links = await page.evaluate(LINKS_JS)
            final_url = page.url
    except PlaywrightError as exc:
        error = error or clean(exc.message.splitlines()[0])
    finally:
        result.update(
            status_code=status, final_url=final_url, error=error, failed_elements=len(failed),
            js_error_count=len(js_errors), js_errors=" | ".join(js_errors[:20]),
        )
        await page.close()
    return result, links, headers.get("retry-after")


def crawl(start_url, whole_host, delay, csv_path, stop, report=lambda done, queued, url: None,
          limit=None, parallel=1):
    """Crawl and write csv_path. Returns a sentence saying how the crawl ended.

    whole_host: True follows the entered host and checks external links once;
                False stays under the entered path.
    delay: (min, max) seconds each tab waits before opening its next page.
    stop: threading.Event that ends the crawl early.
    limit: most URLs to open, or None.
    parallel: how many pages to load at once.
    """
    return asyncio.run(_run(normalise_input(start_url), whole_host, delay, csv_path, stop, report, limit, parallel))


async def _run(start, whole_host, delay, csv_path, stop, report, limit, parallel):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel="chrome")
        # The file stays open during the crawl so that Excel cannot lock it before the results are in.
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as file:
            rows = [("", "", start, start, "internal")]  # source, text, link, URL to load, type
            results = {}
            try:
                context = await browser.new_context(accept_downloads=False, service_workers="block")
                await context.add_init_script(INIT_JS)
                return await _crawl(context, start, whole_host, delay, stop, report, limit, parallel, rows, results)
            finally:
                writer = csv.writer(file, delimiter=DELIMITER)
                writer.writerow(COLUMNS)
                for source, text, link, target, kind in rows:
                    result = results.get(target, {"error": NOT_CHECKED})
                    row = dict(result, source_page=source, link_text=text, link_url=link, link_type=kind)
                    writer.writerow([safe_cell(row.get(column, "")) for column in COLUMNS])


async def _crawl(context, start, whole_host, delay, stop, report, limit, parallel, rows, results):
    host = urlsplit(start).netloc
    folder = "/" if whole_host else folder_of(urlsplit(start).path)
    queue, queued = deque([start]), {start}
    collected = set()  # final URLs whose links are already in rows
    blocked = opened = 0
    resume_at = 0  # no tab loads anything before this time; set when the server asks to slow down
    ended_early = ""

    def in_scope(url):
        parts = urlsplit(url)
        return parts.netloc == host and in_folder(parts.path, folder)

    def progress(text):
        waiting = len(queue) if limit is None else min(len(queue), limit - opened)
        report(len(results), waiting, text)

    async def may_load(wait):
        """Wait, then say whether the crawl is still going."""
        ready_at = time.monotonic() + wait
        while not (stop.is_set() or ended_early):
            remaining = max(ready_at, resume_at) - time.monotonic()
            if remaining <= 0:
                return True
            await asyncio.sleep(min(remaining, 0.1))
        return False

    async def visit(url):
        nonlocal host, folder, blocked, resume_at, ended_early
        if not await may_load(0 if url == start else random.uniform(*delay)):
            return
        progress(url)
        internal = url == start or urlsplit(url).netloc == host

        for attempt in range(MAX_RETRIES + 1):
            result, links, retry_after = await load_page(context, url)
            if not internal or result["status_code"] not in (429, 503) or attempt == MAX_RETRIES:
                break
            progress(f"server asked to slow down, waiting to retry {url}")
            resume_at = max(resume_at, time.monotonic() + retry_after_seconds(retry_after))
            if not await may_load(0):
                break
        results[url] = result

        if internal and result["status_code"]:
            blocked = blocked + 1 if result["status_code"] in BLOCKED else 0
            if blocked >= MAX_BLOCKED_IN_A_ROW:
                ended_early = (f"Ended early: the server refused {blocked} pages in a row "
                               f"(last status {result['status_code']}). Results so far are saved. "
                               "Try again later with a longer wait between pages.")

        try:
            final = normalise(result["final_url"])
        except ValueError:
            return
        if url == start:
            # example.com may redirect to www.example.com, or /blog to /en/blog.
            host = urlsplit(final).netloc
            if not in_folder(urlsplit(final).path, folder):
                folder = folder_of(urlsplit(final).path)
        if not internal or not in_scope(final) or final in collected:
            return
        collected.add(final)

        for text, href in links:
            try:
                target = normalise(href)
            except ValueError:
                rows.append((final, clean(text), href, None, "other"))
                continue
            kind = "internal" if urlsplit(target).netloc == host else "external"
            wanted = whole_host or in_scope(target)
            rows.append((final, clean(text), href, target if wanted else None, kind))
            if wanted and target not in queued:
                queued.add(target)
                queue.append(target)

    # The start page is the only one queued at first, so it always settles the scope on its own.
    tabs = set()
    try:
        while True:
            while (queue and len(tabs) < parallel and (limit is None or opened < limit)
                   and not stop.is_set() and not ended_early):
                opened += 1
                tabs.add(asyncio.create_task(visit(queue.popleft())))
            if not tabs:
                break
            done, tabs = await asyncio.wait(tabs, return_when=asyncio.FIRST_COMPLETED)
            for tab in done:
                tab.result()  # raises if the browser itself failed
    finally:
        for tab in tabs:
            tab.cancel()
        await asyncio.gather(*tabs, return_exceptions=True)

    if ended_early:
        return ended_early
    if stop.is_set():
        return "Stopped. Results so far are saved."
    if queue:
        return f"Page limit reached: {len(results)} URLs checked, at least {len(queue)} left."
    return f"Finished: {len(results)} URLs checked."
