from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

import requests
from requests.adapters import HTTPAdapter

from . import mealie_slots
from .config import resolve_mealie_api_key, resolve_mealie_url
from .reporting import Progress


def _short_text(value: str, max_len: int = 240) -> str:
    text = value.replace("\n", " ").strip()
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 3]}..."


def _item_key(item: Any) -> str | None:
    """What makes a listed item unique: its id, else its slug."""
    if not isinstance(item, dict):
        return None
    for field in ("id", "slug"):
        value = item.get(field)
        if value not in (None, ""):
            return f"{field}:{value}"
    return None


# Recipe lists are read sorted on the slug, which is unique, so paging is
# stable and progress reads in a predictable order.
RECIPE_ORDER = "slug"


def collect_pages(fetch, url, on_page=None):
    """Collect Mealie envelopes using one shared next-link policy.

    *on_page(collected, total)* is called after each page when given; *total*
    is Mealie's reported item count, or None.
    """
    items = []
    # Without a stable order a row can show up on two pages; keep the first.
    seen: set[str] = set()
    while url:
        data = fetch(url)
        if isinstance(data, list):
            return items + data
        if not isinstance(data, dict) or "items" not in data:
            return data if not items else items
        page = data["items"]
        if not isinstance(page, list):
            raise ValueError("Invalid Mealie pagination items")
        for item in page:
            key = _item_key(item)
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            items.append(item)
        if on_page is not None:
            total = data.get("total")
            on_page(len(items), total if isinstance(total, int) else None)
        url = MealieApiClient._resolve_next_url(url, data.get("next"))
    return items


CONNECT_TIMEOUT_SECONDS = 5


def mealie_unreachable(exc: BaseException) -> bool:
    """A timeout, a refused connection or a 502/503/504: Mealie didn't answer,
    which says nothing about the request itself."""
    seen: set[int] = set()
    err: BaseException | None = exc
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        if isinstance(err, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
            return True
        status = getattr(getattr(err, "response", None), "status_code", None)
        if status in (502, 503, 504):
            return True
        err = err.__cause__
    return False


class RecipeDeleteRefused(Exception):
    """Mealie refused to delete a recipe because of a conflict in its own database."""

    def __init__(self, slug: str) -> None:
        super().__init__(
            "Mealie couldn't delete this recipe because of a database conflict on its side "
            "(a known Mealie bug, mealie-recipes/mealie#6890). The recipe is unchanged."
        )
        self.slug = slug


class RecipeDeleteUncertain(Exception):
    """A delete failed in an unclear way (a timeout, say) and Mealie couldn't
    say afterwards whether the recipe is still there. Keep its copy."""

    def __init__(self, slug: str, cause: Exception) -> None:
        super().__init__(f"{cause} (couldn't confirm it's still in Mealie, so its copy is kept)")
        self.slug = slug


@dataclass
class MealieApiClient:
    base_url: str
    api_key: str
    timeout_seconds: int = 30
    retries: int = 3
    backoff_seconds: float = 0.4
    # urllib3 defaults to 10 pooled connections. Callers run this client from
    # thread pools (task workers, the overview metrics fetch), and once the
    # worker count exceeds the pool urllib3 discards connections and pays a
    # fresh TCP/TLS handshake per request, so the ceiling is set explicitly.
    pool_maxsize: int = 20
    # The connection test turns this off: an address that redirects is
    # reported, not followed, so the token only goes to the address checked.
    follow_redirects: bool = True

    @classmethod
    def from_env(cls) -> "MealieApiClient":
        """The client most jobs use: the configured Mealie, with room for the
        slow answers of a library-wide run."""
        return cls(
            base_url=resolve_mealie_url(),
            api_key=resolve_mealie_api_key(required=True),
            timeout_seconds=60,
            retries=3,
            backoff_seconds=0.4,
        )

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        if mealie_slots.lane() == "light":
            # A quick change that finds Mealie not answering stops with a plain
            # message rather than pressing a busy server with retries.
            self.retries = min(self.retries, 1)
        self.session = self._build_session()
        # Routes this server turned out not to have, so they're asked once.
        self._missing_routes: set[str] = set()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        if self.api_key.strip():  # none yet while signing in
            session.headers["Authorization"] = f"Bearer {self.api_key.strip()}"
        pool_size = max(int(self.pool_maxsize), 1)
        adapter = HTTPAdapter(
            max_retries=self._build_retry_policy(),
            pool_connections=pool_size,
            pool_maxsize=pool_size,
        )
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        return session

    def _build_retry_policy(self) -> object:
        retry_count = max(self.retries, 0)
        if retry_count == 0:
            return 0

        # Import lazily to avoid hard IDE/type-checker dependency on urllib3 symbols.
        try:
            retry_mod = __import__("urllib3.util.retry", fromlist=["Retry"])
            retry_cls = getattr(retry_mod, "Retry", None)
            if retry_cls is not None:
                return retry_cls(
                    total=retry_count,
                    # An address that doesn't answer won't start answering on the
                    # third try; fail fast so pages can say Mealie is unreachable.
                    connect=min(retry_count, 1),
                    read=retry_count,
                    backoff_factor=max(self.backoff_seconds, 0.0),
                    status_forcelist=(429, 500, 502, 503, 504),
                    # Read and status retries only for methods safe to send twice.
                    # A POST that timed out or got a 502 may already have been
                    # done by Mealie, so replaying it can create a recipe twice.
                    # urllib3 still retries any method on a failed connect,
                    # where nothing reached Mealie.
                    allowed_methods=frozenset({"GET", "PUT", "PATCH", "DELETE"}),
                    raise_on_status=False,
                )
        except Exception:
            pass

        # Fallback to requests' integer retry handling if urllib3 Retry class is unavailable.
        return retry_count

    @staticmethod
    def _strip_none_params(url: str) -> str:
        """Remove query params whose value is the literal string 'None'."""
        parts = urlsplit(url)
        params = parse_qs(parts.query, keep_blank_values=True)
        cleaned = {k: v for k, v in params.items() if v != ["None"]}
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(cleaned, doseq=True), parts.fragment))

    @staticmethod
    def _resolve_next_url(current_url: str, next_link: Any) -> str | None:
        if not isinstance(next_link, str) or not next_link:
            return None
        if next_link.lower().startswith(("http://", "https://")):
            # The bearer token goes with every page, so an absolute link is
            # asked of the host and scheme already in use, never another
            # host or plain http.
            link = urlsplit(next_link)
            next_link = urlunsplit(("", "", link.path or "/", link.query, ""))

        if next_link.startswith("/"):
            base = urlsplit(current_url)
            rel = urlsplit(next_link)
            path = rel.path
            # Mealie may return '/recipes?...' even when requests target '/api/recipes?...'.
            if base.path.startswith("/api/") and not path.startswith("/api/"):
                path = f"/api{path}"
            return MealieApiClient._strip_none_params(
                urlunsplit((base.scheme, base.netloc, path, rel.query, rel.fragment))
            )

        return MealieApiClient._strip_none_params(urljoin(current_url, next_link))

    def _make_url(self, path_or_url: str) -> str:
        if path_or_url.lower().startswith(("http://", "https://")):
            return path_or_url
        if not path_or_url.startswith("/"):
            path_or_url = f"/{path_or_url}"
        return f"{self.base_url}{path_or_url}"

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: int | None = None,
    ) -> requests.Response:
        """Send one request and return the response whatever its status.

        For callers that tell error statuses apart themselves (a connection
        test, an import that treats 409 as "already there"). Failing to get
        an answer at all still raises ``requests.HTTPError``, with the
        original exception (timeout, refused connection) as its cause.
        """
        return self._request_raw(method, path_or_url, params=params, json=json, timeout=timeout, check=False)

    def _request_raw(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: int | None = None,
        check: bool = True,
        files: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> requests.Response:
        url = self._make_url(path_or_url)
        # An upload or a form needs requests to set its own Content-Type.
        headers = {"Content-Type": None} if files or data else None
        try:
            # Shared with every other running job, so together they don't swamp Mealie.
            with mealie_slots.request_slot():
                response = self.session.request(
                    method,
                    url,
                    params=params,
                    json=json,
                    files=files,
                    data=data,
                    headers=headers,
                    # Connecting should be quick; answering can take a while on a big library.
                    timeout=(CONNECT_TIMEOUT_SECONDS, timeout or self.timeout_seconds),
                    allow_redirects=self.follow_redirects,
                )
        except requests.RequestException as exc:
            raise requests.HTTPError(f"{method} {url} failed: {exc}") from exc

        if check and response.status_code >= 400:
            details = _short_text(response.text)
            try:
                payload = response.json()
                details = _short_text(str(payload))
            except ValueError:
                pass
            raise requests.HTTPError(
                f"{method} {url} failed ({response.status_code}): {details}",
                response=response,
            )
        return response

    def request_json(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        timeout: int | None = None,
    ) -> Any:
        response = self._request_raw(method, path_or_url, params=params, json=json, timeout=timeout)
        try:
            return response.json()
        except ValueError as exc:
            raise requests.HTTPError(f"{method} {response.url} returned non-JSON response") from exc

    def get_paginated(
        self,
        path_or_url: str,
        *,
        per_page: int = 1000,
        timeout: int | None = None,
        on_page=None,
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        """Every item of a Mealie collection, page by page.

        *order_by* names a unique field to sort on; recipe lists default to
        the slug. Without one Mealie leaves the order to the database, which
        can move rows between pages while they are read.
        """
        next_url = self._make_url(path_or_url)
        if order_by is None and urlsplit(next_url).path.rstrip("/").endswith("/recipes"):
            order_by = RECIPE_ORDER

        if "perPage=" not in next_url and "per_page=" not in next_url:
            join_char = "&" if "?" in next_url else "?"
            next_url = f"{next_url}{join_char}perPage={per_page}"
        def ordered(url: str) -> str:
            # Every page, not only the first: a next link that leaves the
            # order out would otherwise read the rest unsorted.
            if order_by and "orderBy=" not in url:
                url = f"{url}{'&' if '?' in url else '?'}orderBy={order_by}&orderDirection=asc"
            return url

        data = collect_pages(lambda url: self.request_json("GET", ordered(url), timeout=timeout), next_url, on_page)
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def count_paginated(self, path_or_url: str, *, timeout: int | None = None) -> int:
        """Return how many items a collection holds.

        Mealie's pagination envelope reports ``total``, so a single
        one-item request answers this without downloading the collection.
        Servers that omit the field fall back to a full pagination pass, so
        the caller gets a correct count either way.
        """
        url = self._make_url(path_or_url)
        join_char = "&" if "?" in url else "?"
        data = self.request_json("GET", f"{url}{join_char}perPage=1", timeout=timeout)
        if isinstance(data, dict):
            total = data.get("total")
            if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
                return total
            if isinstance(total, str) and total.isdigit():
                return int(total)
        return len(self.get_paginated(path_or_url, timeout=timeout))

    def get_recipes(self, *, per_page: int = 1000) -> list[dict[str, Any]]:
        progress: Progress | None = None

        def on_page(collected: int, total: int | None) -> None:
            nonlocal progress
            if progress is None and total and total > per_page:  # only worth showing past one page
                progress = Progress("Reading the recipe list", total)
            if progress is not None:
                progress.advance(collected - progress.done)

        return self.get_paginated("/recipes", per_page=per_page, timeout=60, on_page=on_page)

    def get_recipe(self, slug: str) -> dict[str, Any]:
        data = self.request_json("GET", f"/recipes/{slug}", timeout=60)
        if not isinstance(data, dict):
            raise requests.HTTPError(f"GET /recipes/{slug} returned invalid payload type: {type(data).__name__}")
        return data

    def recipe_exists(self, slug: str) -> bool | None:
        """Whether Mealie still has a recipe: True, False, or None if it couldn't tell."""
        try:
            response = self._request_raw("GET", f"/recipes/{slug}", timeout=60, check=False)
        except requests.RequestException:
            return None
        if response.status_code == 404:
            return False
        if response.status_code == 200:
            return True
        return None

    def patch_recipe(self, slug: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = self.request_json("PATCH", f"/recipes/{slug}", json=payload, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def delete_recipe(self, slug: str) -> None:
        """Delete a recipe. Returns once it's gone, even if the delete itself
        answered with an error (a busy Mealie can time out on a delete it still
        finishes). Raises if it's still there, RecipeDeleteRefused when Mealie's
        own database blocks it, and RecipeDeleteUncertain when it can't tell."""
        try:
            self._request_raw("DELETE", f"/recipes/{slug}", timeout=60)
        except requests.HTTPError as exc:
            response = exc.response
            # Mealie answers every database integrity error on a recipe with
            # 400 "Recipe already exists", even on a delete. There it means
            # leftover rows in Mealie's database block the delete.
            if response is not None and response.status_code == 400 and "already exists" in (response.text or ""):
                raise RecipeDeleteRefused(slug) from exc
            still_there = self.recipe_exists(slug)
            if still_there is False:
                return
            if still_there is None:
                raise RecipeDeleteUncertain(slug, exc) from exc
            raise

    def create_recipe(self, name: str) -> str:
        """Create an empty recipe and return its slug."""
        response = self._request_raw("POST", "/recipes", json={"name": name}, timeout=60)
        return response.text.strip().strip('"')

    def recipe_export_formats(self) -> dict[str, Any]:
        """Mealie's recipe export formats, like {"json": ["raw"], "zip": ["zip"]}; {} if it has none."""
        try:
            data = self.request_json("GET", "/recipes/exports", timeout=30)
        except requests.HTTPError as exc:
            if self.is_missing_route(exc):
                return {}
            raise
        return data if isinstance(data, dict) else {}

    def export_recipe_zip(self, slug: str) -> bytes:
        """One recipe as Mealie's zip export: its JSON and its image."""
        response = self._request_raw("GET", f"/recipes/{slug}/exports", params={"template_name": "zip"}, timeout=120)
        return response.content

    def import_recipe_zip(self, archive: bytes) -> str:
        """Create a recipe from Mealie's zip export and return its slug."""
        response = self._request_raw(
            "POST", "/recipes/create/zip",
            files={"archive": ("recipe.zip", archive, "application/zip")},
            timeout=120,
        )
        return response.text.strip().strip('"')

    def get_recipe_image(self, recipe_id: str) -> bytes | None:
        """A recipe's original image, or None when it has none."""
        response = self._request_raw("GET", f"/media/recipes/{recipe_id}/images/original.webp", timeout=60, check=False)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise requests.HTTPError(
                f"GET image of recipe {recipe_id} failed ({response.status_code})", response=response
            )
        return response.content or None

    def upload_recipe_image(self, slug: str, image: bytes, extension: str = "webp") -> None:
        self._request_raw(
            "PUT", f"/recipes/{slug}/image",
            files={"image": (f"original.{extension}", image, f"image/{extension}")},
            data={"extension": extension},
            timeout=120,
        )

    def sign_in(self, username: str, password: str) -> requests.Response:
        """Ask Mealie for a session token; the response is returned whatever its status."""
        return self._request_raw(
            "POST", "/auth/token", data={"username": username, "password": password}, timeout=20, check=False)

    def create_api_key(self, name: str) -> dict[str, Any]:
        """A new API key for the signed-in user: ``{"id", "name", "token"}``."""
        data = self.request_json("POST", "/users/api-tokens", json={"name": name}, timeout=20)
        if not isinstance(data, dict) or not data.get("token"):
            raise requests.HTTPError("Mealie didn't return the new API key.")
        return data

    def delete_api_key(self, key_id: int | str) -> None:
        self._request_raw("DELETE", f"/users/api-tokens/{key_id}", timeout=20)

    def get_about(self) -> dict[str, Any]:
        """Fetch Mealie server info from /about. Returns empty dict on failure."""
        try:
            data = self.request_json("GET", "/about", timeout=10)
            if isinstance(data, dict):
                return data
        except requests.HTTPError:
            pass
        # Fallback: some versions expose it at /admin/about (requires admin token).
        try:
            data = self.request_json("GET", "/admin/about", timeout=10)
            if isinstance(data, dict):
                return data
        except requests.HTTPError:
            pass
        return {}

    def parse_ingredients(self, ingredients: list[str], strategy: str) -> list[dict[str, Any]]:
        data = self.request_json(
            "POST",
            "/parser/ingredients",
            json={"parser": strategy, "ingredients": ingredients},
            timeout=60,
        )
        if not isinstance(data, list):
            raise requests.HTTPError(f"Unexpected parser response type: {type(data).__name__}")
        return [item for item in data if isinstance(item, dict)]

    def patch_recipe_ingredients(self, slug: str, ingredients: list[dict[str, Any]]) -> dict[str, Any]:
        return self.patch_recipe(slug, {"recipeIngredient": ingredients})

    def get_organizer_items(self, endpoint: str, *, per_page: int = 1000) -> list[dict[str, Any]]:
        return self.get_paginated(f"/organizers/{endpoint}", per_page=per_page, timeout=60)

    def create_organizer_item(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = self.request_json("POST", f"/organizers/{endpoint}", json=payload, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def delete_organizer_item(self, endpoint: str, item_id: str) -> None:
        self._request_raw("DELETE", f"/organizers/{endpoint}/{item_id}", timeout=60)

    def rename_organizer_item(self, endpoint: str, item_id: str, name: str) -> dict[str, Any]:
        """Rename a tag, category or tool. Recipe links are kept."""
        data = self.request_json("PUT", f"/organizers/{endpoint}/{item_id}", json={"name": name}, timeout=60)
        return data if isinstance(data, dict) else {}

    def merge_organizer_item(self, endpoint: str, source_id: str, target_id: str) -> dict[str, Any]:
        """Merge one tag/category into another (Mealie v3.25+).

        Mealie repoints every recipe from the source to the target and then
        deletes the source. Only ``tags`` and ``categories`` have this route;
        use :meth:`is_missing_route` to tell an older server from a bad id.
        """
        data = self.request_json(
            "POST",
            f"/organizers/{endpoint}/merge",
            json={"fromId": source_id, "toId": target_id},
            timeout=60,
        )
        if isinstance(data, dict):
            return data
        return {}

    def list_foods(self, *, per_page: int = 1000) -> list[dict[str, Any]]:
        return self.get_paginated("/foods", per_page=per_page, timeout=60)

    def create_food(self, name: str, group_id: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name}
        try:
            data = self.request_json("POST", "/foods", json=payload, timeout=60)
        except requests.HTTPError as exc:
            if not group_id or not self._is_http_422(exc):
                raise
            data = self.request_json("POST", "/foods", json={**payload, "groupId": group_id}, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def merge_food(self, source_id: str, target_id: str) -> dict[str, Any]:
        return self.request_json("PUT", "/foods/merge",
                                 json={"fromFood": source_id, "toFood": target_id}, timeout=60)

    def list_units(self, *, per_page: int = 1000) -> list[dict[str, Any]]:
        return self.get_paginated("/units", per_page=per_page, timeout=60)

    def create_unit(
        self,
        name: str,
        abbreviation: str = "",
        *,
        plural_name: str = "",
        plural_abbreviation: str = "",
        description: str = "",
        fraction: bool = True,
        use_abbreviation: bool = False,
        standard_unit: str = "",
        standard_quantity: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": name,
            "fraction": fraction,
            "useAbbreviation": use_abbreviation,
        }
        if abbreviation:
            payload["abbreviation"] = abbreviation
        if plural_name:
            payload["pluralName"] = plural_name
        if plural_abbreviation:
            payload["pluralAbbreviation"] = plural_abbreviation
        if description:
            payload["description"] = description
        if standard_unit:
            payload["standardUnit"] = standard_unit
        if standard_quantity is not None:
            payload["standardQuantity"] = standard_quantity
        data = self.request_json("POST", "/units", json=payload, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def merge_unit(self, source_id: str, target_id: str) -> dict[str, Any]:
        return self.request_json("PUT", "/units/merge",
                                 json={"fromUnit": source_id, "toUnit": target_id}, timeout=60)

    def list_labels(self, *, per_page: int = 1000) -> list[dict[str, Any]]:
        return self.get_paginated("/groups/labels", per_page=per_page, timeout=60)

    def create_label(self, name: str, *, color: str = "#959595") -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "color": color}
        data = self.request_json("POST", "/groups/labels", json=payload, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def update_label(self, label: dict[str, Any]) -> dict[str, Any]:
        data = self.request_json("PUT", f"/groups/labels/{label['id']}", json=label, timeout=60)
        return data if isinstance(data, dict) else {}

    def update_food(self, food: dict[str, Any]) -> dict[str, Any]:
        data = self.request_json("PUT", f"/foods/{food['id']}", json=food, timeout=60)
        return data if isinstance(data, dict) else {}

    def delete_label(self, label_id: str) -> None:
        self._request_raw("DELETE", f"/groups/labels/{label_id}", timeout=60)

    def merge_label(self, source_id: str, target_id: str) -> dict[str, Any] | None:
        """Merge one label into another with Mealie's own route (v3.29+).

        Mealie moves foods and shopping-list items to the target and deletes
        the source. Returns None when the server has no such route (it
        answers 405), so the caller can move foods itself.
        """
        try:
            data = self.request_json(
                "POST", "/groups/labels/merge", json={"fromId": source_id, "toId": target_id}, timeout=120
            )
        except requests.HTTPError as exc:
            if self.is_missing_route(exc):
                return None
            raise
        return data if isinstance(data, dict) else {}

    def update_unit(self, unit: dict[str, Any]) -> dict[str, Any]:
        data = self.request_json("PUT", f"/units/{unit['id']}", json=unit, timeout=60)
        return data if isinstance(data, dict) else {}

    def delete_food(self, food_id: str) -> None:
        self._request_raw("DELETE", f"/foods/{food_id}", timeout=60)

    def delete_unit(self, unit_id: str) -> None:
        self._request_raw("DELETE", f"/units/{unit_id}", timeout=60)

    @staticmethod
    def _is_http_404(exc: Exception) -> bool:
        if not isinstance(exc, requests.HTTPError):
            return False
        response = getattr(exc, "response", None)
        return bool(response is not None and response.status_code == 404)

    @staticmethod
    def is_missing_route(exc: Exception) -> bool:
        """True when the server has no such route, as opposed to a missing record.

        Before v3.25, ``POST /organizers/tags/merge`` falls through to the
        ``/organizers/tags/{id}`` route and returns 405. A 404 with FastAPI's
        generic ``Not Found`` detail also means the route is absent; a merge
        whose ids do not exist returns 404 with a specific detail instead.
        """
        if not isinstance(exc, requests.HTTPError):
            return False
        response = getattr(exc, "response", None)
        if response is None:
            return False
        if response.status_code == 405:
            return True
        if response.status_code != 404:
            return False
        try:
            payload = response.json()
        except ValueError:
            return True
        return not isinstance(payload, dict) or payload.get("detail") == "Not Found"

    @classmethod
    def _is_missing_item_route(cls, exc: Exception) -> bool:
        """Like :meth:`is_missing_route`, for a fixed path under an ``/{item_id}`` route.

        Before v3.29, ``GET /foods/empty`` is read as ``GET /foods/{item_id}``
        and fails with 422 because "empty" isn't a UUID.
        """
        if cls.is_missing_route(exc):
            return True
        if not cls._is_http_422(exc):
            return False
        try:
            detail = exc.response.json().get("detail")
        except (ValueError, AttributeError):
            return False
        return isinstance(detail, list) and any(
            isinstance(d, dict) and list(d.get("loc") or [])[:2] == ["path", "item_id"] for d in detail
        )

    def get_empty(self, path: str) -> list[dict[str, Any]] | None:
        """Read one of Mealie's "unused" lists (v3.29+), or None when the server has none.

        ``path`` is ``/foods/empty``, ``/organizers/tools/empty`` or
        ``/groups/labels/empty``. Mealie counts shopping-list use for foods
        and labels too. Other errors are raised.
        """
        if path in self._missing_routes:
            return None
        try:
            data = self.request_json("GET", path, timeout=60)
        except requests.HTTPError as exc:
            if not self._is_missing_item_route(exc):
                raise
            self._missing_routes.add(path)
            return None
        if not isinstance(data, list):
            self._missing_routes.add(path)
            return None
        return [item for item in data if isinstance(item, dict)]

    @staticmethod
    def _is_http_422(exc: Exception) -> bool:
        if not isinstance(exc, requests.HTTPError):
            return False
        response = getattr(exc, "response", None)
        return bool(response is not None and response.status_code == 422)

    def list_cookbooks(self, *, per_page: int = 1000) -> list[dict[str, Any]]:
        return self.get_paginated("/households/cookbooks", per_page=per_page, timeout=60)

    def get_cookbook(self, cookbook_id: str) -> dict[str, Any]:
        data = self.request_json("GET", f"/households/cookbooks/{cookbook_id}", timeout=60)
        if not isinstance(data, dict):
            raise requests.HTTPError(f"Mealie sent no cookbook for {cookbook_id}.")
        return data

    def update_cookbook(self, cookbook: dict[str, Any]) -> dict[str, Any]:
        data = self.request_json("PUT", f"/households/cookbooks/{cookbook['id']}", json=cookbook, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def list_tools(self, *, per_page: int = 1000) -> list[dict[str, Any]]:
        try:
            return self.get_paginated("/organizers/tools", per_page=per_page, timeout=60)
        except requests.HTTPError as exc:
            if not self._is_http_404(exc):
                raise
        # Backward compatibility for servers exposing tools at top-level.
        return self.get_paginated("/tools", per_page=per_page, timeout=60)

    def count_tools(self) -> int:
        """Count tools, mirroring list_tools' fallback for older servers."""
        try:
            return self.count_paginated("/organizers/tools", timeout=60)
        except requests.HTTPError as exc:
            if not self._is_http_404(exc):
                raise
        return self.count_paginated("/tools", timeout=60)

    def create_tool(self, name: str) -> dict[str, Any]:
        try:
            data = self.request_json(
                "POST",
                "/organizers/tools",
                json={"name": name, "householdsWithTool": []},
                timeout=60,
            )
            if isinstance(data, dict):
                return data
            return {}
        except requests.HTTPError as exc:
            if not self._is_http_404(exc):
                raise
        # Backward compatibility for servers exposing tools at top-level.
        data = self.request_json("POST", "/tools", json={"name": name}, timeout=60)
        if isinstance(data, dict):
            return data
        return {}

    def merge_tool(self, source_id: str, target_id: str) -> dict[str, Any]:
        """Merge one tool into another, with the same payload the tag/category merge takes.

        Only a missing route (404 Not Found / 405) moves on to the older
        top-level route; any other error is the server's real answer.
        """
        payload = {"fromId": source_id, "toId": target_id}
        last_exc: Exception | None = None
        for route in ("/organizers/tools/merge", "/tools/merge"):
            try:
                data = self.request_json("POST", route, json=payload, timeout=60)
            except requests.HTTPError as exc:
                if not self.is_missing_route(exc):
                    raise
                last_exc = exc
                continue
            return data if isinstance(data, dict) else {}
        from .kept_recipes import own_edit  # imports this module

        # Mealie 3.28 has no tool merge route. Move recipe links through the
        # supported recipe API, verifying them before removing the source.
        tools = {str(t.get("id")): t for t in self.list_tools()}
        if source_id == target_id or source_id not in tools or target_id not in tools:
            raise requests.HTTPError("Both distinct tools must still exist before merging.") from last_exc
        query = urlencode({"queryFilter": 'tools.id IN [' + json.dumps(source_id) + ']'})
        recipes = self.get_paginated(f"/recipes?{query}", timeout=60)
        moved = 0
        for recipe in recipes:
            ref = str(recipe.get("id") or recipe.get("slug") or "")
            if not ref:
                raise requests.HTTPError("A recipe has no address; the source tool was kept.")
            current = self.get_recipe(ref)
            links = current.get("tools") or []
            if not any(str(t.get("id")) == source_id for t in links):
                continue
            updated = [t for t in links if str(t.get("id")) != source_id]
            if not any(str(t.get("id")) == target_id for t in updated):
                updated.append(tools[target_id])
            own_edit(self, str(current.get("slug") or ref), lambda: self.patch_recipe(ref, {"tools": updated}), read=current)
            saved = self.get_recipe(ref)
            ids = {str(t.get("id")) for t in saved.get("tools") or []}
            if source_id in ids or target_id not in ids:
                raise requests.HTTPError("Couldn't verify a recipe's tool changes; the source tool was kept.")
            moved += 1
        if self.count_paginated(f"/recipes?{query}", timeout=60):
            raise requests.HTTPError("Recipes still use the source tool. It was kept; retry the merge.")
        self.delete_organizer_item("tools", source_id)
        return {"merged": moved}
