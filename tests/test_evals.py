"""The eval files themselves must make sense, or the numbers mean nothing."""
import json
from pathlib import Path

from app.models import MustHave
from app.parse import FEATURES

EVALS = Path(__file__).parent.parent / "evals"


def test_eval_files_are_complete():
    asks = json.loads((EVALS / "requests.json").read_text())
    houses = json.loads((EVALS / "houses.json").read_text())
    assert len(asks) == 20 and len({h["key"] for h in houses}) == len(houses)
    for a in asks:
        assert ("ask" in a) != ("must" in a)
        MustHave.model_validate(a.get("must", {}))
        assert set(a.get("must", {})) <= set(MustHave.model_fields) and set(a.get("nice", [])) <= set(FEATURES)
