import logging
import os
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError
from flask import Flask, jsonify, request

API_PREFIX = "/api"

app = Flask(__name__)
app.logger.setLevel(logging.INFO)
app.config["JSON_SORT_KEYS"] = False

_cached_table = None
_cached_table_name = None


def _get_dynamodb_table():
    """Return (and cache) the DynamoDB Table object using env configuration."""
    table_name = os.environ.get("DYNAMODB_TABLE")
    if not table_name:
        raise RuntimeError("DYNAMODB_TABLE environment variable is required")

    global _cached_table, _cached_table_name
    if _cached_table is not None and _cached_table_name == table_name:
        return _cached_table

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    resource_kwargs = {"region_name": region} if region else {}
    dynamodb = boto3.resource("dynamodb", **resource_kwargs)

    _cached_table = dynamodb.Table(table_name)
    _cached_table_name = table_name
    return _cached_table


@app.get(API_PREFIX)
def api_root():
    return jsonify({"service": "backend", "status": "ok", "prefix": API_PREFIX})


app.add_url_rule(f"{API_PREFIX}/", "api_root_slash", api_root)


@app.get(f"{API_PREFIX}/healthz")
def healthz():
    return jsonify({"status": "healthy"})


@app.post(f"{API_PREFIX}/items")
def create_item():
    payload = request.get_json(silent=True) or {}
    raw_id = payload.get("id")
    raw_value = payload.get("value")
    if raw_id is None or raw_value is None:
        return (
            jsonify({"error": "Request body must include 'id' and 'value' fields."}),
            400,
        )

    item = {
        "id": str(raw_id),
        "value": str(raw_value),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        table = _get_dynamodb_table()
        table.put_item(Item=item, ConditionExpression=Attr("id").not_exists())
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return jsonify({"error": "Item already exists."}), 409
        app.logger.exception("DynamoDB put_item failed: %s", exc)
        return jsonify({"error": "Failed to store item."}), 502
    except BotoCoreError as exc:
        app.logger.exception("DynamoDB error: %s", exc)
        return jsonify({"error": "Failed to connect to DynamoDB."}), 502

    return jsonify(item), 201


@app.get(f"{API_PREFIX}/items/<string:item_id>")
def get_item(item_id: str):
    try:
        table = _get_dynamodb_table()
        response = table.get_item(Key={"id": item_id})
    except RuntimeError as exc:
        return jsonify({"error": str(exc)}), 500
    except (ClientError, BotoCoreError) as exc:
        app.logger.exception("DynamoDB get_item failed: %s", exc)
        return jsonify({"error": "Failed to fetch item."}), 502

    item = response.get("Item")
    if not item:
        return jsonify({"error": f"Item '{item_id}' not found."}), 404

    return jsonify(item), 200


if __name__ == "__main__":
    # Useful defaults for local testing; production should set host/port via env.
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), debug=True)
