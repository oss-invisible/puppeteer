import asyncio

import pytest

from invisible_puppeteer import errors
from invisible_puppeteer.target import Target


def test_a_cdp_session_is_refused_by_name():
    target = Target(None, "page", "t1")
    with pytest.raises(errors.PyppeteerError,
                       match="^createCDPSession is not supported by this browser$"):
        asyncio.run(target.createCDPSession())
