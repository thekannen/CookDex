"""A small Mealie on 127.0.0.1 that records every request, for running jobs' real commands.

It holds a library with something for each cleanup to find: two recipes from
one page, an entry that isn't a recipe, a messy name, a slug that doesn't match
its name, a yield kept as text, unparsed ingredients, and near-duplicate foods,
units, tags and categories. Writes change what later reads return, so a job
that checks its work sees it done. It also answers OpenAI-style chat requests,
for the AI jobs.

Run ``python -m tests.mealie_server --port 9000`` to use it by hand.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlsplit

from slugify import slugify

STAMP = "2026-11-01T10:00:00+00:00"
GROUP_ID = str(uuid.UUID(int=1))
USER_ID = str(uuid.UUID(int=2))
SIGN_IN = {"username": "qa", "password": "right-password"}
# POSTs that only ask a question: Mealie's parser and scraper, and the AI service.
READ_ONLY_POSTS = {"/api/parser/ingredients", "/api/recipes/test-scrape-url", "/v1/chat/completions"}


def _id(number: int) -> str:
    return str(uuid.UUID(int=number))


def _recipe(number: int, name: str, *lines: str, steps: tuple[str, ...] = (), slug: str = "", **fields: Any) -> dict[str, Any]:
    return {
        "id": _id(1000 + number), "groupId": GROUP_ID, "userId": USER_ID, "householdId": _id(3),
        "name": name, "slug": slug or slugify(name), "description": "", "image": None, "rating": None,
        "recipeYield": "", "recipeYieldQuantity": 0, "recipeServings": 4, "orgURL": "",
        "totalTime": None, "prepTime": None, "performTime": None, "cookTime": None,
        "createdAt": STAMP, "updatedAt": STAMP, "dateAdded": "2026-11-01", "dateUpdated": STAMP, "lastMade": None,
        "tags": [], "recipeCategory": [], "tools": [], "nutrition": {}, "settings": {}, "extras": {}, "notes": [],
        "assets": [], "comments": [],
        "recipeIngredient": [
            {"quantity": None, "unit": None, "food": None, "note": line, "display": line, "title": None,
             "originalText": line, "referenceId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{name}/{line}"))}
            for line in lines
        ],
        "recipeInstructions": [{"id": str(uuid.uuid5(uuid.NAMESPACE_URL, s)), "title": "", "summary": "", "text": s,
                                "ingredientReferences": []} for s in steps],
        **fields,
    }


def _library() -> dict[str, list[dict[str, Any]]]:
    cook = ("Simmer everything in a large pot for forty minutes, then serve hot.",)
    page = "https://recipes.example.com/tomato-soup"

    def named(first: int, *names: str, **extra: Any) -> list[dict[str, Any]]:
        slugs = [slugify(n) for n in names]  # unique in Mealie, so a repeat gets a number
        return [{"id": _id(first + i), "groupId": GROUP_ID, "name": n, "createdAt": STAMP, "updatedAt": STAMP,
                 "slug": slugs[i] if slugs[i] not in slugs[:i] else f"{slugs[i]}-{i}", **copy.deepcopy(extra)}
                for i, n in enumerate(names)]

    return {
        "recipes": [
            _recipe(1, "Tomato Soup", "2 cups tomatoes", "1 onion", steps=cook, orgURL=page),
            _recipe(2, "Tomato Soup Again", "2 cups tomatoes", steps=cook, orgURL=page),
            _recipe(3, "Privacy Policy"),
            _recipe(4, "How To Make The Best Chicken Curry Recipe | Example Kitchen", "1 pound chicken breast", "2 tablespoons curry powder",
                    steps=cook, orgURL="https://recipes.example.com/chicken-curry"),
            _recipe(5, "Beef Stew", "2 pounds beef", "3 carrots", steps=cook, slug="old-beef-stew"),
            _recipe(6, "Banana Bread", "3 bananas", "2 cups flour", steps=cook, recipeYield="Serves 8", recipeServings=0),
        ],
        "foods": named(100, "tomato", "Tomato", "onion", "chicken breast", pluralName=None, description="", aliases=[], extras={}, labelId=None, label=None),
        "units": named(200, "cup", "Cup", "tablespoon", pluralName=None, abbreviation="", pluralAbbreviation="", description="",
                       useAbbreviation=False, fraction=True, aliases=[], extras={}),
        "labels": named(300, "Produce", color="#959595"),
        "tags": named(400, "Chicken", "Gluten Free", "gluten-free", "Soup", recipes=[]),
        "categories": named(500, "Dinner", "dinner", "Bread", recipes=[]),
        "tools": named(600, "Dutch Oven", householdsWithTool=[]),
        "cookbooks": named(700, "Gluten Free Dinners", description="", public=False, position=1, householdId=_id(3),
                           queryFilterString=f'tags.id IN ["{_id(402)}"]'),
    }


_COLLECTIONS = {
    "/recipes": "recipes", "/foods": "foods", "/units": "units", "/groups/labels": "labels",
    "/organizers/tags": "tags", "/organizers/categories": "categories", "/organizers/tools": "tools",
    "/households/cookbooks": "cookbooks",
}


class MealieServer:
    """``with MealieServer() as mealie:`` serves until the block ends."""

    def __init__(self, port: int = 0) -> None:
        self.items = _library()
        self.requests: list[tuple[str, str]] = []
        self.about = {"version": "v3.33.0", "production": True, "allowPasswordLogin": True, "enableOidc": False}
        self.user: dict[str, Any] = {"admin": True, "canManage": True, "canOrganize": True}
        self.sign_in_status = 200  # what Mealie answers the right password with
        self.api_keys: dict[int, str] = {}  # like SQLite, a deleted last id goes to the next key
        self.redirects: dict[str, str] = {}  # path: where it sends the caller instead
        self._keys_made = 0
        self._key_dates: dict[int, str] = {}
        self._lock = Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = dict(parse_qsl(raw.decode()))  # a form, as Mealie's sign-in takes
                with fake._lock:
                    status, reply = fake.handle(
                        self.command, self.path, body,
                        bearer=self.headers.get("Authorization", "").removeprefix("Bearer "),
                        form=self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"),
                    )
                data = json.dumps(reply).encode()
                self.send_response(status)
                if status == 307:
                    self.send_header("Location", fake.redirects[urlsplit(self.path).path])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

            def log_message(self, *_args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._server.daemon_threads = True
        self.origin = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.url = f"{self.origin}/api"

    def __enter__(self) -> "MealieServer":
        Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    def serve_forever(self) -> None:
        self._server.serve_forever()

    @property
    def writes(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p in self.requests if m != "GET" and not (m == "POST" and p in READ_ONLY_POSTS)]

    # Answers ---------------------------------------------------------------

    def _knows(self, bearer: str) -> bool:
        return bearer in {"session-token", "qa", "test"} | {f"made-key-{number}" for number in self.api_keys}

    def handle(self, method: str, target: str, body: Any, *, bearer: str = "session-token", form: bool = False) -> tuple[int, Any]:
        parts = urlsplit(target)
        self.requests.append((method, parts.path))
        path = parts.path.removeprefix("/api")
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        if parts.path in self.redirects:
            return 307, {}
        if parts.path.startswith("/api/") and path not in {"/app/about", "/auth/token"} and not self._knows(bearer):
            return 401, {"detail": "Could not validate credentials"}
        if path == "/auth/token" and not form:
            return 422, {"detail": "Field required"}
        if path == "/auth/token":
            wrong = body != SIGN_IN
            status = 401 if wrong else self.sign_in_status
            return status, {"access_token": "session-token", "token_type": "bearer"} if status == 200 else {"detail": "Unauthorized"}
        if path == "/users/api-tokens":
            number = max(self.api_keys, default=0) + 1
            self.api_keys[number] = body["name"]
            self._keys_made += 1
            self._key_dates[number] = f"2026-12-01T10:00:{self._keys_made:02}+00:00"
            return 201, {"id": number, "name": body["name"], "token": f"made-key-{number}"}
        if path.startswith("/users/api-tokens/"):
            return 200, {"name": self.api_keys.pop(int(path.rsplit("/", 1)[1]), "")}
        special = self._special(method, path, body)
        if special is not None:
            return 200, special
        for prefix in sorted(_COLLECTIONS, key=len, reverse=True):
            if path == prefix or path.startswith(prefix + "/"):
                return self._collection(method, _COLLECTIONS[prefix], path[len(prefix) + 1:], query, body)
        return 404, {"detail": "Not Found"}

    def _special(self, method: str, path: str, body: Any) -> Any:
        if path in {"/app/about", "/admin/about", "/about"}:
            return self.about
        if path in {"/users/self", "/groups/self", "/households/self"}:
            return {"id": GROUP_ID if path == "/groups/self" else USER_ID, "groupId": GROUP_ID, "householdId": _id(3),
                    "username": "qa", "fullName": "QA", "name": "Home", "slug": "home", "group": "Home",
                    "tokens": [{"id": i, "name": n, "createdAt": self._key_dates.get(i)} for i, n in self.api_keys.items()], **self.user}
        if path == "/recipes/exports":
            return {"json": ["raw"], "zip": [], "jinja2": []}
        if path == "/admin/backups":
            return {"imports": [], "templates": []} if method == "GET" else {"error": False, "message": "Backup created"}
        if path == "/parser/ingredients":
            return [{"input": line, "confidence": {"average": 0.5},
                     "ingredient": {"quantity": 1, "unit": None, "food": {"name": line}, "note": "", "display": line}}
                    for line in body["ingredients"]]
        if path == "/recipes/test-scrape-url":
            return {"name": "Fresh from the page", "description": "Read again.", "recipeIngredient": ["2 cups tomatoes", "1 onion", "salt"],
                    "recipeInstructions": [{"text": "Simmer everything for forty minutes."}, {"text": "Serve hot."}]}
        if path == "/v1/chat/completions":
            prompt = json.dumps(body)
            reply = [{"slug": r["slug"], "categories": ["Dinner"], "tags": ["Soup"], "tools": []}
                     for r in self.items["recipes"] if re.search(rf"(?<![\w-]){re.escape(r['slug'])}(?![\w-])", prompt)]
            return {"choices": [{"message": {"role": "assistant", "content": json.dumps(reply)}, "finish_reason": "stop"}]}
        return None

    def _collection(self, method: str, kind: str, key: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        items = self.items[kind]
        if not key and method == "GET":
            size = int(query.get("perPage", 50))
            size = len(items) or 1 if size < 0 else size
            page = int(query.get("page", 1))
            return 200, {"page": page, "per_page": size, "total": len(items), "total_pages": -(-len(items) // size) or 1,
                         "items": items[(page - 1) * size: page * size], "next": None, "previous": None}
        if key == "empty" and method == "GET":
            return 200, [i for i in items if not i.get("recipes")]
        if not key and method == "POST":
            made = {**copy.deepcopy(items[0]), "id": str(uuid.uuid4()), "slug": slugify(body["name"]), **body}
            items.append(made)
            return 201, made["slug"] if kind == "recipes" else made
        if key == "merge":
            source = next(str(v) for k, v in body.items() if k.lower().startswith("from"))
            self.items[kind] = [i for i in items if i["id"] != source]
            return 200, {"message": "merged", "error": False}
        found = next((i for i in items if key in (i["id"], i.get("slug"))), None)
        if found is None:
            return 404, {"detail": "Not Found"}
        if method == "DELETE":
            items.remove(found)
        elif method in {"PATCH", "PUT"}:
            found.update(body)
            if kind == "recipes" and "name" in body and "slug" not in body:
                found["slug"] = slugify(body["name"])
            found["updatedAt"] = "2026-11-02T10:00:00+00:00"
        return 200, found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=9000)
    server = MealieServer(parser.parse_args().port)
    print(f"Fake Mealie at {server.url}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
