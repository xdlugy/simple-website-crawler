"""Run: python -m unittest   (needs Google Chrome; uses only local test sites)"""
import tempfile
import threading
import time
import unittest
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import crawler
from app import is_problem, parse_delay, parse_limit, read_csv, sort_key

BLOG = """<title>Blog</title>
<a href="/blog/post">=1+1</a> <a href="/blog/post#comments">Zażółć</a>
<a href="/blog/missing">missing</a> <a href="/blog/empty404">empty</a> <a href="/blog/moved">moved</a>
<a href="/blog/file.zip">zip</a> <a href="/blog/busy">busy</a>
<a href="mailto:a@example.com">mail</a> <a href="/blogger">other folder</a>
<a href="{external}/page">external</a>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        site = self.server
        site.hits[self.path] += 1
        status, headers, body = 200, {}, "<p>ok"
        if self.path == "/blog/":
            body = BLOG.format(external=site.external)
        elif self.path == "/blog/post":
            body = "<img src=/blog/no.png><script>undefinedFunction()</script><a href=/blog/>back</a>"
        elif self.path in ("/blog/missing", "/blog/no.png"):
            status, body = 404, "<p>not found"
        elif self.path == "/blog/empty404":
            status, body = 404, ""
        elif self.path == "/blog/moved":
            status, headers = 301, {"Location": "/blog/post"}
        elif self.path == "/blog/file.zip":
            headers, body = {"Content-Type": "application/zip"}, "PK"
        elif self.path == "/blog/busy" and site.hits[self.path] == 1:
            status, headers = 429, {"Retry-After": "0"}
        elif self.path == "/page":
            body = "<a href=/deeper>must not be followed</a>"
        elif self.path == "/wall/":
            body = "".join(f"<a href=/wall/{n}>{n}</a>" for n in range(9))
        elif self.path.startswith("/wall/"):
            status = 403
        elif self.path == "/slow/":
            body = "".join(f"<a href=/slow/{n}>{n}</a>" for n in range(8))
        elif self.path.startswith("/slow/"):
            with site.lock:
                site.loading += 1
                site.most_loading = max(site.most_loading, site.loading)
            time.sleep(0.7)
            with site.lock:
                site.loading -= 1
        elif self.path == "/pause/":
            body = "".join(f"<a href=/pause/{n}>{n}</a>" for n in range(4))
        elif self.path.startswith("/pause/"):
            with site.lock:
                site.times.append(time.monotonic())
                if len(site.times) == 1:
                    status, headers = 429, {"Retry-After": "3"}
        data = body.encode()
        self.send_response(status)
        for name, value in ({"Content-Type": "text/html; charset=utf-8"} | headers).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def serve(external=""):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.hits, server.external = Counter(), external
    server.lock, server.loading, server.most_loading, server.times = threading.Lock(), 0, 0, []
    server.address = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class CrawlTest(unittest.TestCase):
    def setUp(self):
        self.other = serve()
        self.site = serve(self.other.address)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.csv = Path(folder.name) / "out.csv"
        for server in (self.other, self.site):
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def crawl(self, path, whole_host=False, **kwargs):
        message = crawler.crawl(self.site.address + path, whole_host, (0, 0), self.csv,
                                kwargs.pop("stop", threading.Event()), **kwargs)
        return message, [dict(zip(crawler.COLUMNS, row)) for row in read_csv(self.csv)]

    def test_location_mode(self):
        message, rows = self.crawl("/blog/")
        self.assertIn("Finished", message)
        by_text = {row["link_text"]: row for row in rows}

        post = by_text["'=1+1"]
        self.assertEqual((post["status_code"], post["failed_elements"], post["js_error_count"]), ("200", "1", "1"))
        self.assertIn("undefinedFunction", post["js_errors"])
        self.assertTrue(post["load_ms"].isdigit() and post["slowest_element"].endswith("/no.png"))
        self.assertEqual(by_text["Zażółć"]["status_code"], "200")
        self.assertEqual(self.site.hits["/blog/post"], 2)  # once itself, once through the redirect

        for text, status in {"missing": "404", "empty": "404", "zip": "200", "busy": "200"}.items():
            self.assertEqual((by_text[text]["status_code"], by_text[text]["error"]), (status, ""), text)
        self.assertEqual(self.site.hits["/blog/busy"], 2)
        self.assertTrue(by_text["moved"]["final_url"].endswith("/blog/post"))
        self.assertEqual(sum(row["link_text"] == "back" for row in rows), 1)

        for text in ("mail", "other folder", "external"):
            self.assertEqual(by_text[text]["error"], "not checked", text)
        self.assertEqual((self.site.hits["/blogger"], sum(self.other.hits.values())), (0, 0))

    def test_all_links_mode(self):
        _, rows = self.crawl("/blog/", whole_host=True)
        by_text = {row["link_text"]: row for row in rows}
        self.assertEqual(by_text["other folder"]["status_code"], "200")
        self.assertEqual((by_text["external"]["link_type"], by_text["external"]["status_code"]), ("external", "200"))
        self.assertEqual((self.other.hits["/page"], self.other.hits["/deeper"]), (1, 0))

    def test_ends_after_five_blocked_pages(self):
        message, rows = self.crawl("/wall/")
        self.assertIn("refused 5 pages", message)
        self.assertEqual(sum(row["status_code"] == "403" for row in rows), 5)
        self.assertEqual(len(rows), 10)

    def test_page_limit(self):
        for parallel in (1, 3):
            self.site.hits.clear()
            message, rows = self.crawl("/slow/", limit=4, parallel=parallel)
            self.assertIn("Page limit reached: 4 URLs checked, at least 5 left", message)
            self.assertEqual(sum(n for path, n in self.site.hits.items() if path.startswith("/slow/")), 4)
            self.assertEqual(sum(row["error"] == "not checked" for row in rows), 5)

    def test_parallel(self):
        for parallel in (1, 4):
            self.site.most_loading = 0
            message, rows = self.crawl("/slow/", parallel=parallel)
            self.assertEqual(self.site.most_loading, parallel)
            self.assertIn("Finished: 9 URLs", message)
            self.assertEqual({row["status_code"] for row in rows}, {"200"})

    def test_slow_down_pauses_every_tab(self):
        message, rows = self.crawl("/pause/", parallel=2)
        self.assertEqual({row["status_code"] for row in rows}, {"200"})
        # At most the second tab's page was already on its way; everything else waits.
        first, *others = self.site.times
        self.assertLessEqual(sum(t - first < 2.9 for t in others), 1)

    def test_blocked_with_parallel_tabs(self):
        message, rows = self.crawl("/wall/", parallel=3)
        self.assertIn("Ended early", message)
        self.assertLessEqual(sum(row["status_code"] == "403" for row in rows), 7)

    def test_stop_saves_results(self):
        stop = threading.Event()
        message, rows = self.crawl("/blog/", stop=stop, report=lambda *args: stop.set())
        self.assertIn("Stopped", message)
        self.assertEqual((rows[0]["status_code"], rows[1]["error"]), ("200", "not checked"))

    def test_unreachable_site(self):
        self.other.shutdown()
        self.other.server_close()
        crawler.crawl(self.other.address, False, (0, 0), self.csv, threading.Event())
        self.assertIn("ERR_CONNECTION_REFUSED", read_csv(self.csv)[0][crawler.COLUMNS.index("error")])


class HelperTest(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(crawler.normalise_input(" Example.com:443#x "), "https://example.com/")
        for bad in ("", "mailto:a@b.c", "ftp://example.com"):
            self.assertRaises(ValueError, crawler.normalise_input, bad)
        self.assertEqual([crawler.folder_of(p) for p in ("/", "/blog", "/blog/", "/blog/a.html")],
                         ["/", "/blog/", "/blog/", "/blog/"])
        self.assertTrue(crawler.in_folder("/blog", "/blog/"))
        self.assertFalse(crawler.in_folder("/blogger", "/blog/"))

    def test_retry_after(self):
        self.assertEqual([crawler.retry_after_seconds(v) for v in ("5", "999", None, "junk")], [5, 120, 30, 30])
        self.assertEqual(crawler.retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT"), 0)

    def test_delay(self):
        self.assertEqual(parse_delay("0,5", " 2 "), (0.5, 2))
        for bad in (("", "1"), ("-1", "1"), ("3", "1"), ("nan", "1"), ("1", "inf")):
            self.assertRaises(ValueError, parse_delay, *bad)

    def test_limit(self):
        self.assertEqual([parse_limit(text) for text in ("", " 25 ")], [None, 25])
        for bad in ("0", "-1", "1.5", "x"):
            self.assertRaises(ValueError, parse_limit, bad)

    def test_table(self):
        self.assertEqual(sorted(["", "b", "100", "20"], key=sort_key), ["20", "100", "b", ""])
        row = [""] * len(crawler.COLUMNS)
        self.assertFalse(is_problem(row))
        row[crawler.COLUMNS.index("status_code")] = "404"
        self.assertTrue(is_problem(row))


if __name__ == "__main__":
    unittest.main()
