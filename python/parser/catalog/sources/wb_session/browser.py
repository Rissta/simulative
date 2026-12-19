import asyncio
import logging
import time

from selenium.common.exceptions import TimeoutException
from seleniumbase import Driver


logger = logging.getLogger(__name__)
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36')
URL = "https://www.wildberries.ru/"
COOKIE_NEED = "x_wbaas_token"


def close_browser(driver):
    # SeleniumBase opens its own CDP event loop in the browser worker thread.
    loop = getattr(getattr(driver, "cdp", None), "loop", None)
    try:
        driver.quit()
    finally:
        if isinstance(loop, asyncio.AbstractEventLoop) and not loop.is_closed() and not loop.is_running():
            try:
                # Drain queued callbacks, then cancel and await remaining tasks before closing the loop.
                with asyncio.Runner(loop_factory=lambda: loop) as runner:
                    runner.run(asyncio.sleep(0))
            finally:
                asyncio.set_event_loop(None)


class WebdriverCookies:
    def __init__(self, user_agent: str = None, url: str = None, cookie_need: str = None):
        self.user_agent = user_agent or USER_AGENT
        self.url = url or URL
        self.cookie_need = cookie_need or COOKIE_NEED

    def get_token(self) -> str | None:
        logging.getLogger("uc.connection").setLevel(logging.WARNING)
        driver = Driver(uc=True, headed=False, headless=True, agent=self.user_agent)
        try:
            driver.set_page_load_timeout(30)
            try:
                driver.open(self.url)
            except TimeoutException:
                logger.debug("Страница WB всё ещё загружается. Проверяем сессию.")
            for _ in range(3):
                cookies = driver.execute_cdp_cmd("Network.getAllCookies", {})
                for cookie in cookies.get("cookies", []):
                    if cookie.get("name") == self.cookie_need:
                        logger.info("Сессия Wildberries получена через Chrome.")
                        return cookie.get("value")
                time.sleep(5)
            return None
        finally:
            close_browser(driver)


def get_token() -> str | None:
    return WebdriverCookies().get_token()
