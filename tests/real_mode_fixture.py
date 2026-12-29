"""Serve ephemeral signing keys and a durable mock receipt in the staging test network."""
import json
from pathlib import Path

from claimreview.mock_insurer import app


@app.get("/jwks")
def signing_keys():
    return json.loads(Path("/fixture/jwks.json").read_text())
