"""Read the public, complete alphabetical PIF ATP singles report."""
from __future__ import annotations

from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener

URL = "https://www.protennislive.com/posting/ramr/singles_entry_alpha.pdf"
MAX_BYTES = 5 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download_report() -> bytes:
    with build_opener(_NoRedirect()).open(URL, timeout=12) as response:
        if response.status != 200 or response.geturl() != URL:
            raise ValueError("invalid_response")
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
            raise ValueError("invalid_pdf")
        return data


def qualify_report() -> dict:
    """Read-only dry run. Do not retain documents or HTTP bodies."""
    from shutil import which
    result = {"pdftotext": bool(which("pdftotext"))}
    try:
        data = download_report()
        result.update(http_status=200, size=len(data))
    except HTTPError as error:
        result["http_status"] = error.code
    except Exception:
        result["error"] = "report_unavailable"
    return result
