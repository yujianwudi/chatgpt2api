"""Local Docker probe. Never follow redirects, use proxies or log responses."""
import json
from http.client import HTTPConnection, HTTPException


def _get(path: str) -> bytes:
    conn = HTTPConnection("127.0.0.1", 80, timeout=2)
    try:
        conn.request("GET", path)
        with conn.getresponse() as res:
            if res.status != 200:
                raise SystemExit(f"{path}: HTTP {res.status}")
            body = res.read(65537)
            if len(body) > 65536:
                raise SystemExit(f"{path}: unexpected response size")
            return body
    except (OSError, HTTPException) as exc:
        raise SystemExit(f"{path}: {type(exc).__name__}") from None
    finally:
        conn.close()


def main() -> None:
    try:
        version = json.loads(_get("/version"))
        if not isinstance(version, dict) or not version.get("version"):
            raise SystemExit("/version: missing version")
        if json.loads(_get("/readyz")) != {"status": "ready"}:
            raise SystemExit("/readyz: not ready")
    except (ValueError, RecursionError):
        raise SystemExit("Invalid health response") from None
    home = _get("/")
    if b'id="app"' not in home or b"</html>" not in home:
        raise SystemExit("/: invalid console page")


if __name__ == "__main__":
    main()
