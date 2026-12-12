"""Project-specific exceptions."""


class CrawlerError(Exception):
    """Base class for expected crawler failures."""


class ConfigError(CrawlerError):
    """Configuration is missing or invalid."""


class InputError(CrawlerError):
    """A user-supplied URL or argument is invalid."""


class BrowserError(CrawlerError):
    """Chrome could not be launched or connected to."""


class CDPError(CrawlerError):
    """A Chrome DevTools Protocol command failed."""


class AuthRequiredError(CrawlerError):
    """The page requires manual login or verification."""


class ArticleParseError(CrawlerError):
    """A WeChat article or history page could not be parsed."""


class StoreConflict(CrawlerError):
    """An article already exists and overwrite was not requested."""
