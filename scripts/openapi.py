import argparse
import json

from claimreview.api import app
from claimreview.schema import ReviewEvent


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--contract", choices=["api", "review-event"], default="api")
    arguments = parser.parse_args()
    schema = app.openapi() if arguments.contract == "api" else ReviewEvent.model_json_schema()
    print(json.dumps(schema, indent=2))
