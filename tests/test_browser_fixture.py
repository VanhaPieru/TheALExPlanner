"""The shared Chromium of tests/conftest.py (one per worker): a stale route handler's error must not break the NEXT test.

Cause of the intermittent "Browser.new_context: Response has been disposed" under ``pytest -n auto``: Playwright's sync API
stores an error raised inside an event listener (a ``route`` handler that does ``route.fetch()`` then ``resp.json()``
while its page or context is being closed: the body read fails with "Response has been disposed") on the connection and
throws it at the NEXT API call, whatever that call is. The connection is the worker's one shared browser, so the next
call is the first ``browser.new_context()`` of the following test: a different test each time, never reproducible alone.
The ``browser`` fixture retries that one call once, on that one message; every other error still fails.
"""
import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright is not installed (test-only)")
from playwright.sync_api import Error  # noqa: E402


def _leave_stale_error(browser, message):
    """What a route handler that failed after its test's context closed leaves on the connection."""
    browser._impl_obj._connection._error = Error(message)


def test_a_stale_route_handlers_error_does_not_fail_the_next_new_context(browser):
    _leave_stale_error(browser, "Response has been disposed")
    ctx = browser.new_context()                      # used to raise "Browser.new_context: Response has been disposed"
    try:
        page = ctx.new_page()
        page.set_content("<p>ok</p>")
        assert page.inner_text("p") == "ok"
    finally:
        ctx.close()
    assert browser._impl_obj._connection._error is None


def test_any_other_stale_error_still_fails(browser):
    _leave_stale_error(browser, "Something else broke in a handler")
    with pytest.raises(Error, match="Something else broke"):
        browser.new_context()
    ctx = browser.new_context()                      # the error was delivered once: the next call is clean
    ctx.close()
