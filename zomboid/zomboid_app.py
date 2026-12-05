from __future__ import annotations
import argparse
import csv
import io
import sys
import unittest
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from typing import Callable, Iterable, Iterator, Sequence
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CSV_PATH = BASE_DIR / "items.csv"
INDEX_HTML_PATH = BASE_DIR / "index.html"
class ZomboidError(Exception):
    """Error"""
class ParseError(ZomboidError):
    """Error"""
class UnsupportedFormatError(ZomboidError):
    """Error"""
class ItemNotFoundError(ZomboidError):
    """Error"""

@dataclass(frozen=True)
class Item:
    id: int
    name: str
    type: str
    condition: str
    amount: int
    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "type": self.type,
                "condition": self.condition, "amount": self.amount}
@dataclass(frozen=True)
class Page:
    items: Sequence[Item]
    page: int
    page_size: int
    total_items: int

    @property
    def total_pages(self) -> int:
        return max(1, ceil(self.total_items / self.page_size))

class ItemReader:
    def read(self, path: str | Path) -> Iterator[Item]:
        raise NotImplementedError

class CsvItemReader(ItemReader):
    REQUIRED = ("id", "name", "type", "condition", "amount")

    def __init__(self, delimiter: str = ",") -> None:
        self._delimiter = delimiter

    def read(self, path: str | Path) -> Iterator[Item]:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            yield from self.parse(fh)

    def parse(self, fh: Iterable[str]) -> Iterator[Item]:
        reader = csv.DictReader(fh, delimiter=self._delimiter)
        if reader.fieldnames is None:
            return
        fields = {f.strip().lower(): f for f in reader.fieldnames if f}
        missing = [c for c in self.REQUIRED if c not in fields]
        if missing:
            raise ParseError(f"Missing columns: {', '.join(missing)}")
        for row in reader:
            if not any((v or "").strip() for v in row.values() if v is not None):
                continue
            yield self._parse_row(row, fields, reader.line_num)

    @staticmethod
    def _parse_row(row: dict, fields: dict, line: int) -> Item:
        try:
            def get(key: str) -> str:
                return (row[fields[key]] or "").strip()
            name = get("name")
            if not name:
                raise ValueError("empty name")
            amount = int(float(get("amount")))
            if amount < 0:
                raise ValueError("negative amount")
            return Item(int(float(get("id"))), name, get("type"), get("condition"), amount)
        except (ValueError, TypeError) as exc:
            raise ParseError(f"Line {line}: {exc}") from exc

class ReaderRegistry:
    def __init__(self) -> None:
        self._factories: dict[str, Callable[[], ItemReader]] = {}

    def register(self, extension: str, factory: Callable[[], ItemReader]) -> None:
        self._factories[extension.lower()] = factory

    def for_path(self, path: str | Path) -> ItemReader:
        ext = Path(path).suffix.lower()
        try:
            return self._factories[ext]()
        except KeyError:
            raise UnsupportedFormatError(
                f"No reader for '{ext}' files (supported: {', '.join(sorted(self._factories))})"
            ) from None

    @property
    def extensions(self) -> list[str]:
        return sorted(self._factories)

def default_registry() -> ReaderRegistry:
    registry = ReaderRegistry()
    registry.register(".csv", CsvItemReader)
    return registry

class InventoryRepository:
    def __init__(self, items: Iterable[Item] = ()) -> None:
        self._items: list[Item] = []
        self._by_id: dict[int, list[Item]] = defaultdict(list)
        self._names_lower: list[str] = []
        for item in items:
            self.add(item)

    @classmethod
    def from_file(cls, path: str | Path, registry: ReaderRegistry | None = None) -> "InventoryRepository":
        return cls((registry or default_registry()).for_path(path).read(path))

    def add(self, item: Item) -> None:
        self._items.append(item)
        self._by_id[item.id].append(item)
        self._names_lower.append(item.name.lower())

    def __len__(self) -> int:
        return len(self._items)

    def slice(self, start: int, stop: int) -> list[Item]:
        return self._items[start:stop]

    def by_id(self, item_id: int) -> list[Item]:
        return list(self._by_id.get(item_id, ()))

    def search_name(self, query: str) -> list[Item]:
        q = query.strip().lower()
        if not q:
            return []
        return [it for it, n in zip(self._items, self._names_lower) if q in n]

    def by_exact_name(self, name: str) -> list[Item]:
        q = name.strip().lower()
        return [it for it, n in zip(self._items, self._names_lower) if n == q]

    def all(self) -> list[Item]:
        return list(self._items)

class InventoryService:
    def __init__(self, repository: InventoryRepository) -> None:
        self._repo = repository

    def list_items(self, page: int = 1, page_size: int = 20) -> Page:
        if page < 1:
            raise ValueError("page must be >= 1")
        if page_size < 1:
            raise ValueError("page_size must be >= 1")
        start = (page - 1) * page_size
        return Page(self._repo.slice(start, start + page_size), page, page_size, len(self._repo))

    def get_by_id(self, item_id: int) -> list[Item]:
        items = self._repo.by_id(item_id)
        if not items:
            raise ItemNotFoundError(f"Item with id={item_id} not found")
        return items

    def search(self, query: str) -> list[Item]:
        return self._repo.search_name(query)

    def condition_percentages(self, name: str | None = None, weight: str = "amount") -> dict[str, float]:
        items = self._repo.all() if name is None else self._repo.by_exact_name(name)
        if name is not None and not items:
            raise ItemNotFoundError(f"Item named '{name}' not found")
        counter: Counter[str] = Counter()
        for it in items:
            counter[it.condition] += it.amount if weight == "amount" else 1
        total = sum(counter.values())
        if total == 0:
            return {}
        return {cond: round(n * 100 / total, 2) for cond, n in counter.most_common()}


def load_service(path: str | Path | None = None) -> InventoryService:
    return InventoryService(InventoryRepository.from_file(path or DEFAULT_CSV_PATH))

def create_app(service: InventoryService | None = None):
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.responses import HTMLResponse

    service = service or load_service()
    if not INDEX_HTML_PATH.is_file():
        raise FileNotFoundError(f"index.html not found next to the script: {INDEX_HTML_PATH}")
    app = FastAPI(title="Zomboid Accounting System", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/", response_class=HTMLResponse)
    def index():
        return INDEX_HTML_PATH.read_text(encoding="utf-8")

    @app.get("/api/items")
    def list_items(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000)):
        result = service.list_items(page, page_size)
        return {"items": [i.to_dict() for i in result.items], "page": result.page,
                "page_size": result.page_size, "total_items": result.total_items,
                "total_pages": result.total_pages}

    @app.get("/api/items/search")
    def search_items(name: str = Query(..., min_length=1)):
        return [i.to_dict() for i in service.search(name)]

    @app.get("/api/items/{item_id}")
    def get_item(item_id: int):
        try:
            return [i.to_dict() for i in service.get_by_id(item_id)]
        except ItemNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/stats/conditions")
    def condition_stats(name: str | None = None, by: str = Query("amount", pattern="^(amount|records)$")):
        try:
            return service.condition_percentages(name, by)
        except ItemNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    return app

TEST_CSV = """id,name,type,condition,amount
1,Hummer,Tool,Mint,10
2,Nails,Fasteners,New,400
2,Nails,Fasteners,Good,100
3,Garden saw,Tool,Mint,2
4,Canned pork,Food,New,50
"""
def _items(text: str) -> list[Item]:
    return list(CsvItemReader().parse(io.StringIO(text)))

class ReaderTests(unittest.TestCase):
    def test_reads_csv(self):
        items = _items(TEST_CSV)
        self.assertEqual(len(items), 5)
        self.assertEqual(items[0], Item(1, "Hummer", "Tool", "Mint", 10))

    def test_header_case_insensitive(self):
        self.assertEqual(_items("ID,Name,Type,Condition,Amount\n1,A,T,New,1\n")[0].name, "A")

    def test_float_numbers_from_spreadsheets(self):
        item = _items("id,name,type,condition,amount\n1.0,A,T,New,10.0\n")[0]
        self.assertEqual((item.id, item.amount), (1, 10))

    def test_blank_lines_skipped(self):
        self.assertEqual(len(_items("id,name,type,condition,amount\n1,A,T,New,1\n,,,,\n2,B,T,New,1\n")), 2)

    def test_missing_column(self):
        with self.assertRaisesRegex(ParseError, "Missing columns"):
            _items("id,name\n1,A\n")

    def test_invalid_rows(self):
        for row in ("x,A,T,New,1", "1,,T,New,1", "1,A,T,New,abc", "1,A,T,New,-5"):
            with self.subTest(row=row), self.assertRaisesRegex(ParseError, "Line 2"):
                _items(f"id,name,type,condition,amount\n{row}\n")

    def test_empty_file(self):
        self.assertEqual(_items(""), [])

    def test_unsupported_extension(self):
        with self.assertRaises(UnsupportedFormatError):
            default_registry().for_path("data.json")

    def test_new_format_can_be_registered(self):
        class Fake(ItemReader):
            def read(self, path):
                yield Item(1, "X", "T", "New", 1)

        registry = ReaderRegistry()
        registry.register(".JSON", Fake)
        self.assertEqual(next(registry.for_path("a.json").read("a.json")).name, "X")

    def test_read_from_disk(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "items.csv"
            p.write_text("\ufeff" + TEST_CSV, encoding="utf-8")
            self.assertEqual(len(InventoryRepository.from_file(p)), 5)

class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = InventoryService(InventoryRepository(_items(TEST_CSV)))

    def test_pagination(self):
        p1, p3 = self.svc.list_items(1, 2), self.svc.list_items(3, 2)
        self.assertEqual([i.id for i in p1.items], [1, 2])
        self.assertEqual([i.id for i in p3.items], [4])
        self.assertEqual((p1.total_items, p1.total_pages), (5, 3))

    def test_page_out_of_range(self):
        self.assertEqual(self.svc.list_items(10, 2).items, [])

    def test_invalid_pagination(self):
        for page, size in ((0, 10), (1, 0), (-1, 5)):
            with self.subTest(page=page, size=size), self.assertRaises(ValueError):
                self.svc.list_items(page, size)

    def test_get_by_id_all_conditions(self):
        self.assertEqual({i.condition for i in self.svc.get_by_id(2)}, {"New", "Good"})

    def test_get_by_id_not_found(self):
        with self.assertRaises(ItemNotFoundError):
            self.svc.get_by_id(404)

    def test_search(self):
        self.assertEqual([i.name for i in self.svc.search("SAW")], ["Garden saw"])
        self.assertEqual(self.svc.search("zzz"), [])
        self.assertEqual(self.svc.search("  "), [])

    def test_stats_by_amount(self):
        self.assertEqual(self.svc.condition_percentages(), {"New": 80.07, "Good": 17.79, "Mint": 2.14})

    def test_stats_by_records(self):
        self.assertEqual(self.svc.condition_percentages(weight="records"),
                         {"New": 40.0, "Mint": 40.0, "Good": 20.0})

    def test_stats_for_name(self):
        self.assertEqual(self.svc.condition_percentages("nails"), {"New": 80.0, "Good": 20.0})

    def test_stats_unknown_name(self):
        with self.assertRaises(ItemNotFoundError):
            self.svc.condition_percentages("ghost")

    def test_stats_empty_repository(self):
        self.assertEqual(InventoryService(InventoryRepository()).condition_percentages(), {})

    def test_built_in_table_loads(self):
        self.assertGreater(len(load_service().list_items(1, 100).items), 5) 

def _http_tests():
    try:
        from fastapi.testclient import TestClient
    except Exception:
        return None

    class HttpTests(unittest.TestCase):
        def setUp(self):
            self.client = TestClient(create_app(InventoryService(InventoryRepository(_items(TEST_CSV)))))

        def test_list_items(self):
            body = self.client.get("/api/items", params={"page": 1, "page_size": 2}).json()
            self.assertEqual((len(body["items"]), body["total_items"], body["total_pages"]), (2, 5, 3))

        def test_list_validation(self):
            self.assertEqual(self.client.get("/api/items", params={"page": 0}).status_code, 422)
            self.assertEqual(self.client.get("/api/items", params={"page_size": 5000}).status_code, 422)

        def test_get_item(self):
            r = self.client.get("/api/items/2")
            self.assertEqual((r.status_code, len(r.json())), (200, 2))
            self.assertEqual(self.client.get("/api/items/999").status_code, 404)

        def test_search(self):
            r = self.client.get("/api/items/search", params={"name": "saw"})
            self.assertEqual([i["name"] for i in r.json()], ["Garden saw"])
            self.assertEqual(self.client.get("/api/items/search").status_code, 422)

        def test_stats(self):
            self.assertEqual(self.client.get("/api/stats/conditions").json()["New"], 80.07)
            self.assertEqual(self.client.get("/api/stats/conditions", params={"name": "Nails"}).json(),
                             {"New": 80.0, "Good": 20.0})
            self.assertEqual(self.client.get("/api/stats/conditions", params={"name": "ghost"}).status_code, 404)
            self.assertEqual(self.client.get("/api/stats/conditions", params={"by": "foo"}).status_code, 422)

        def test_interface_is_served(self):
            r = self.client.get("/")
            self.assertEqual(r.status_code, 200)
            self.assertIn("Zomboid", r.text)
            self.assertIn("react.production.min.js", r.text)

        def test_swagger_is_disabled(self):
            for path in ("/docs", "/redoc", "/openapi.json"):
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)

    return HttpTests


def run_tests() -> int:
    suite = unittest.TestSuite()
    loader = unittest.defaultTestLoader
    suite.addTests(loader.loadTestsFromTestCase(ReaderTests))
    suite.addTests(loader.loadTestsFromTestCase(ServiceTests))
    http = _http_tests()
    if http:
        suite.addTests(loader.loadTestsFromTestCase(http))
    else:
        print("(HTTP tests skipped: pip install fastapi httpx)")
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1

def main() -> None:
    parser = argparse.ArgumentParser(description="Zomboid Accounting System (web interface)")
    parser.add_argument("file", nargs="?", help="items file (.csv); items.csv next to the script is used if omitted")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--test", action="store_true", help="run the built-in tests and exit")
    args = parser.parse_args()
    if args.test:
        sys.exit(run_tests())
    try:
        import uvicorn
    except ImportError:
        sys.exit("uvicorn is not installed: pip install fastapi uvicorn")
    try:
        service = load_service(args.file)
    except (ZomboidError, OSError) as exc:
        sys.exit(f"Error: {exc}")
    print(f"Open http://{args.host}:{args.port}/  (Ctrl+C to stop)")
    uvicorn.run(create_app(service), host=args.host, port=args.port, log_level="warning")

if __name__ == "__main__":
    main()