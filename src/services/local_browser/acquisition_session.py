"""Short-lived acquisition contexts on the existing local browser broker."""

from contextlib import asynccontextmanager

from .runtime import LocalBrowserUnavailable


@asynccontextmanager
async def offline_context(storage_state):
    """Restore state into a fresh context with no page-controlled network access."""
    from playwright.async_api import async_playwright

    from .broker import managed_browser_endpoint

    endpoint = managed_browser_endpoint()
    if not endpoint:
        raise LocalBrowserUnavailable()
    async with async_playwright() as driver:
        browser = await driver.chromium.connect(endpoint)
        try:
            # No acquired HTML or JavaScript is loaded here. The context hosts
            # only Playwright's storage operations and matches cookies to URLs.
            context = await browser.new_context(
                storage_state=storage_state, offline=True, java_script_enabled=False,
                service_workers="block", accept_downloads=False,
            )
            try:
                await context.route("**/*", lambda route: route.abort())
                await context.route_web_socket("**/*", lambda socket: socket.close())
                yield context
            finally:
                await context.close()
        finally:
            await browser.close()
