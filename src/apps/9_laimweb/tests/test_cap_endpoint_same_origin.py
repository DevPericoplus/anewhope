"""El widget de Cap llama a su endpoint desde la página de laimweb.

Si el endpoint está en otro host que la página, el navegador bloquea el
POST /redeem por CORS y el alta no pasa la verificación. Pasó en dev el
2026-12-08: las páginas se movieron a laimweb.house.loc y el endpoint siguió
en laim.house.loc (laim_qa «La verificación anti-bot no se completa»).
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

import pytest
import yaml

ENVIRONMENTS = Path(__file__).resolve().parents[4] / "infrastructure" / "environments"


@pytest.mark.parametrize("environment", ["silicon", "dev", "pre"])
def test_the_cap_endpoint_is_on_the_laimweb_host(environment: str) -> None:
    env = yaml.safe_load((ENVIRONMENTS / environment / "env.yaml").read_text(encoding="utf-8"))
    page = urlparse(env["laimweb_api_url"])
    cap = urlparse(env["laim_cap_api_endpoint"])
    assert (cap.scheme, cap.netloc) == (page.scheme, page.netloc), (
        f"{environment}: laim_cap_api_endpoint ({cap.netloc}) no está en el host de "
        f"laimweb_api_url ({page.netloc}); el navegador bloquearía el redeem por CORS"
    )
    assert cap.path.startswith("/cap/")
