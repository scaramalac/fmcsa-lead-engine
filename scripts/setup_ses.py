#!/usr/bin/env python3
"""Provision the AWS side of the FMCSA Lead Engine SES integration.

Reads AWS credentials from the standard boto3 environment/credential chain. The
script is idempotent: existing configuration sets, topics, queues, subscriptions,
and identities are reused where possible.
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
OUTREACH_DB = ROOT / "data" / "outreach.db"
CONFIG_SET = "fmcsa-lead-engine"
TOPIC_NAME = "fmcsa-lead-engine-events"
QUEUE_NAME = "fmcsa-lead-engine-events"


def is_already_exists(exc: ClientError) -> bool:
    code = exc.response.get("Error", {}).get("Code", "")
    return code in {"AlreadyExistsException", "ResourceAlreadyExistsException", "QueueNameExists"} or "AlreadyExists" in code


def ensure_configuration_set(ses, name: str) -> None:
    try:
        ses.create_configuration_set(ConfigurationSetName=name)
    except ClientError as exc:
        if not is_already_exists(exc):
            raise


def ensure_event_pipeline(ses, sns, sqs, config_set: str) -> tuple[str, str, str]:
    topic_arn = sns.create_topic(Name=TOPIC_NAME)["TopicArn"]
    queue_url = sqs.create_queue(QueueName=QUEUE_NAME)["QueueUrl"]
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowSesEventTopicToSend",
                "Effect": "Allow",
                "Principal": {"Service": "sns.amazonaws.com"},
                "Action": "sqs:SendMessage",
                "Resource": queue_arn,
                "Condition": {"ArnEquals": {"aws:SourceArn": topic_arn}},
            }
        ],
    }
    sqs.set_queue_attributes(QueueUrl=queue_url, Attributes={"Policy": json.dumps(policy)})

    subscription_arn = None
    for page in sns.get_paginator("list_subscriptions_by_topic").paginate(TopicArn=topic_arn):
        for sub in page.get("Subscriptions", []):
            if sub.get("Protocol") == "sqs" and sub.get("Endpoint") == queue_arn:
                subscription_arn = sub.get("SubscriptionArn")
                break
        if subscription_arn:
            break
    if not subscription_arn:
        subscription_arn = sns.subscribe(TopicArn=topic_arn, Protocol="sqs", Endpoint=queue_arn)["SubscriptionArn"]

    destination = {
        "Enabled": True,
        "MatchingEventTypes": ["SEND", "REJECT", "BOUNCE", "COMPLAINT", "DELIVERY", "RENDERING_FAILURE", "DELIVERY_DELAY"],
        "SnsDestination": {"TopicArn": topic_arn},
    }
    try:
        ses.create_configuration_set_event_destination(
            ConfigurationSetName=config_set,
            EventDestinationName="sqs-suppression-events",
            EventDestination=destination,
        )
    except ClientError as exc:
        if not is_already_exists(exc):
            raise
        ses.update_configuration_set_event_destination(
            ConfigurationSetName=config_set,
            EventDestinationName="sqs-suppression-events",
            EventDestination=destination,
        )
    return topic_arn, queue_url, queue_arn


def ensure_domain_identity(ses, domain: str, config_set: str) -> dict:
    try:
        ses.create_email_identity(EmailIdentity=domain, ConfigurationSetName=config_set)
    except ClientError as exc:
        if not is_already_exists(exc):
            raise
    ses.put_email_identity_configuration_set_attributes(EmailIdentity=domain, ConfigurationSetName=config_set)
    return ses.get_email_identity(EmailIdentity=domain)


def save_local_settings(region: str, sender_email: str, config_set: str, queue_url: str) -> None:
    conn = sqlite3.connect(OUTREACH_DB)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL)")
        for key, value in {
            "region": region,
            "sender_email": sender_email,
            "configuration_set": config_set,
            "sqs_queue_url": queue_url,
        }.items():
            conn.execute(
                "INSERT INTO settings(key,value,updated_at) VALUES(?,?,datetime('now')) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (key, value),
            )
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--domain", required=True, help="Sending domain, for example truckprovider.com")
    parser.add_argument("--sender-email", required=True, help="Sender address at that domain")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--config-set", default=CONFIG_SET)
    parser.add_argument("--request-production", action="store_true", help="Submit the SES production-access request")
    parser.add_argument("--website-url", default="", help="Company website URL required for production access")
    parser.add_argument("--use-case", default="B2B outreach to newly authorized flatbed and step-deck motor carriers about Truck Provider dispatch and back-office services, with suppression of bounces, complaints, and opt-outs.")
    args = parser.parse_args()

    session = boto3.Session(region_name=args.region)
    ses = session.client("sesv2")
    sns = session.client("sns")
    sqs = session.client("sqs")

    ensure_configuration_set(ses, args.config_set)
    topic_arn, queue_url, queue_arn = ensure_event_pipeline(ses, sns, sqs, args.config_set)
    identity = ensure_domain_identity(ses, args.domain, args.config_set)
    save_local_settings(args.region, args.sender_email, args.config_set, queue_url)

    production_requested = False
    if args.request_production:
        if not args.website_url:
            raise SystemExit("--website-url is required with --request-production")
        ses.put_account_details(
            MailType="MARKETING",
            WebsiteURL=args.website_url,
            ContactLanguage="EN",
            UseCaseDescription=args.use_case,
            ProductionAccessEnabled=True,
        )
        production_requested = True

    # Script product: machine-readable provisioning summary and DNS records for operator use.
    print(json.dumps({
        "region": args.region,
        "configuration_set": args.config_set,
        "topic_arn": topic_arn,
        "queue_url": queue_url,
        "queue_arn": queue_arn,
        "identity": identity,
        "production_access_requested": production_requested,
    }, indent=2, default=str))

    dkim = identity.get("DkimAttributes", {})
    tokens = dkim.get("Tokens", [])
    if tokens:
        print("\nAdd these DKIM CNAME records at the domain DNS provider:")
        for token in tokens:
            print(f"  {token}._domainkey.{args.domain}  CNAME  {token}.dkim.amazonses.com")
        print("\nRecommended DNS records if not already present:")
        print(f"  {args.domain}  TXT  v=spf1 include:amazonses.com ~all")
        print(f"  _dmarc.{args.domain}  TXT  v=DMARC1; p=quarantine; rua=mailto:postmaster@{args.domain}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
