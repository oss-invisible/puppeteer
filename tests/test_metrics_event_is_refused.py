import pytest

from invisible_puppeteer import errors
from invisible_puppeteer.page import Page


@pytest.mark.parametrize("method", ["on", "once"])
def test_a_listener_of_metrics_is_refused_by_name(method):
    with pytest.raises(errors.PyppeteerError,
                       match="^metrics is not supported by this browser$"):
        getattr(Page, method)(object.__new__(Page), "metrics", print)
