"""Fail-closed repository and API-origin policy for the GitHub showcase."""

from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass, field
from typing import FrozenSet, Mapping, Optional
from urllib.parse import urlsplit

DEFAULT_API_ORIGIN = "https://api.github.com"
_SEGMENT = r"[A-Za-z0-9_.-]+"
_REPO_RE = re.compile(rf"^({_SEGMENT})/({_SEGMENT})$")
_TRUE = {"1", "true", "yes", "on"}


class PolicyError(PermissionError):
    """A request was refused before network I/O."""


def normalize_repo(repo: str) -> str:
    if not isinstance(repo, str):
        raise PolicyError("repository must be in owner/name form")
    match = _REPO_RE.fullmatch(repo.strip())
    if not match or any(set(part) == {"."} for part in match.groups()):
        raise PolicyError("repository must be in owner/name form")
    return repo.strip().lower()


def normalize_origin(url: str) -> tuple[str, str, int, str]:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise PolicyError("GitHub API origin must be an https URL")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise PolicyError("GitHub API origin must not contain credentials, query or fragment")
    try:
        port = parts.port or 443
    except ValueError:
        raise PolicyError("GitHub API origin has an invalid port") from None
    return "https", parts.hostname.lower(), port, parts.path.rstrip("/")


@dataclass(frozen=True)
class Policy:
    api_origin: str = DEFAULT_API_ORIGIN
    allowed_repos: Optional[FrozenSet[str]] = None
    writes_enabled: bool = False
    write_token: Optional[str] = field(default=None, repr=False)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Policy":
        env = os.environ if env is None else env
        raw_repos = (env.get("GITHUB_ALLOWED_REPOS") or "").strip()
        allowed = None
        if raw_repos:
            allowed = frozenset(normalize_repo(item) for item in raw_repos.split(",") if item.strip())
        origin = (env.get("GITHUB_API_URL") or DEFAULT_API_ORIGIN).strip()
        normalize_origin(origin)
        return cls(
            api_origin=origin.rstrip("/"),
            allowed_repos=allowed,
            writes_enabled=(env.get("GITHUB_WRITES_ENABLED") or "").strip().lower() in _TRUE,
            write_token=(env.get("GITHUB_WRITE_TOKEN") or "").strip() or None,
        )

    def check_read(self, repo: str) -> str:
        repo = normalize_repo(repo)
        if self.allowed_repos is not None and repo not in self.allowed_repos:
            raise PolicyError(f"repository {repo} is not in GITHUB_ALLOWED_REPOS")
        return repo

    def check_write(self, repo: str, read_token: Optional[str] = None) -> str:
        repo = normalize_repo(repo)
        if not self.writes_enabled:
            raise PolicyError("writes are disabled (set GITHUB_WRITES_ENABLED=true to grant)")
        if not self.write_token:
            raise PolicyError("writes need a separate credential in GITHUB_WRITE_TOKEN")
        if read_token and hmac.compare_digest(read_token, self.write_token):
            raise PolicyError("GITHUB_WRITE_TOKEN must differ from GITHUB_TOKEN")
        if not self.allowed_repos:
            raise PolicyError("writes require GITHUB_ALLOWED_REPOS to be set")
        if repo not in self.allowed_repos:
            raise PolicyError(f"repository {repo} is not in GITHUB_ALLOWED_REPOS")
        return repo
