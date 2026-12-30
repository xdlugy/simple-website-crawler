# Simple Website Crawler

A desktop app that checks the `<a>` links of a website in Google Chrome and saves HTTP status codes, load times and JavaScript errors to a CSV file, which it also displays.

## Install and run (Windows)

You need Python 3.10 or newer and Google Chrome.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python app.py
```

## Modes

- **Only this domain and location:** entering `https://example.com/blog/` visits only pages under `/blog/`. Enter the root address to crawl the whole domain. Other links are listed as `not checked`.
- **Every `<a>` link:** follows links across the entered domain. Links to other domains are opened once, but their own links are not followed.

## Limits and speed

- **Page limit:** the most addresses to open, external ones included. Leave it empty for no limit. Links found but not opened are listed as `not checked`. Some sites generate endless addresses (calendars, filters), so set a limit there or press **Stop**; the results so far are saved.
- **Pages at once:** how many pages load in parallel, 1 to 8. Each tab keeps its own random wait, so 4 tabs send about 4 times as many requests. Parallel pages also compete for your connection and the server, so use 1 when load times matter.

## Avoiding bans

- By default the app opens one page at a time and waits a random time between pages, within the range you set.
- If the site answers 429 or 503, all tabs wait as long as the server asks (up to 2 minutes), then the page is retried, at most twice.
- After 5 refused pages in a row (403, 429 or 503) the crawl ends and the results are saved.

The app does not read `robots.txt`. Crawl sites you own or have permission to check.

## CSV columns

One row per link. A page linked from many places is opened once and its result is repeated. The file is UTF-8 and separated by semicolons.

| Column | Meaning |
|---|---|
| `source_page` | Page containing the link; empty for the address you entered |
| `link_text`, `link_url` | Text and target of the link |
| `link_type` | `internal`, `external`, or `other` (`mailto:`, `tel:` and similar) |
| `status_code`, `final_url` | HTTP status and address after redirects |
| `error` | Timeout or connection error, or `not checked` |
| `ttfb_ms`, `dom_ready_ms`, `load_ms` | Time to the first response byte, to DOM ready, and to full load |
| `element_count`, `failed_elements` | Files the page requested (images, scripts, styles and so on), and how many failed |
| `slowest_element`, `slowest_element_ms` | The slowest of those files and its time |
| `js_error_count`, `js_errors` | Uncaught exceptions and console errors; the text lists the first 20 |

Text that starts with `=`, `+`, `-` or `@` gets a leading `'` so that Excel does not run it as a formula.

## Build the .exe

```powershell
.\.venv\Scripts\python -m pip install pyinstaller
.\.venv\Scripts\python -m PyInstaller --onefile --windowed --name SimpleWebsiteCrawler app.py
```

The result is `dist\SimpleWebsiteCrawler.exe`. It runs without Python but still needs Google Chrome. It takes a few seconds to open because it unpacks itself first. It is not signed, so Windows SmartScreen may warn on other computers.

## Tests

```powershell
.\.venv\Scripts\python -m unittest
```
