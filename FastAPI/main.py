from fastapi import FastAPI, HTTPException
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
import boto3
from boto3.dynamodb.conditions import Key
app = FastAPI()

# Defaults = the local lab. Override with environment variables, e.g. in Docker:
#   DYNAMODB_ENDPOINT=http://host.docker.internal:8001  TABLE_NAME=OltTelemetry-loadtest
dynamodb = boto3.resource(
    "dynamodb",
    endpoint_url=os.getenv("DYNAMODB_ENDPOINT", "http://localhost:8001"),
    region_name=os.getenv("AWS_REGION", "us-east-1"),
    aws_access_key_id="dummy",
    aws_secret_access_key="dummy",
)

TABLE_NAME = os.getenv("TABLE_NAME", "OltTelemetry")

existing_tables = [t.name for t in dynamodb.tables.all()]
if TABLE_NAME not in existing_tables:
    table = dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "olt_id", "KeyType": "HASH"},
            {"AttributeName": "timestamp", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "olt_id", "AttributeType": "S"},
            {"AttributeName": "timestamp", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    table.wait_until_exists()
else:
    table = dynamodb.Table(TABLE_NAME)


@app.post("/olt-telemetry")
def receive_olt_metrics(payload: list[dict]):
    try:
        clean_payload = json.loads(json.dumps(payload), parse_float=Decimal)
        timestamp = datetime.now(timezone.utc).isoformat()
        item = {
            "olt_id": "olt-localhost",
            "timestamp": timestamp,
            "ports": clean_payload,
        }
        table.put_item(Item=item)
        return {"status": "saved_to_dynamodb", "timestamp": timestamp, "items": len(payload)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/olt-telemetry")
def get_olt_metrics(limit: int = 10):
    try:
        response = table.query(
            KeyConditionExpression=Key("olt_id").eq("olt-localhost"),
            ScanIndexForward=False,  # Newest timestamps first
            Limit=limit,
        )
        return {
            "count": response.get("Count", 0),
            "items": response.get("Items", []),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))