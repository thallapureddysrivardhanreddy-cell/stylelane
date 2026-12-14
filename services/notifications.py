from __future__ import annotations

import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from flask import current_app

from extensions import db
from models import NotificationLog, Product, Store

logger = logging.getLogger(__name__)


class SNSNotificationService:
    """AWS SNS email/SMS notification adapter using IAM role credentials."""

    @staticmethod
    def _get_client(region: str):
        # Credentials are intentionally omitted so boto3 uses IAM instance profile / task role / SDK chain.
        return boto3.client("sns", region_name=region)

    @classmethod
    def get_status_summary(cls) -> dict[str, Any]:
        cfg = current_app.config
        return {
            "enabled": bool(cfg.get("SNS_ENABLED", False)),
            "region": cfg.get("AWS_REGION", "us-east-1"),
            "topic_arn": cfg.get("SNS_TOPIC_ARN", ""),
            "default_sms": cfg.get("SNS_DEFAULT_SMS", ""),
        }

    @classmethod
    def publish_alert(
        cls,
        subject: str,
        message: str,
        sms_number: str | None = None,
    ) -> list[NotificationLog]:
        """Publish an alert to AWS SNS topic and/or SMS, or log locally when SNS is disabled."""
        cfg = current_app.config
        sns_enabled = bool(cfg.get("SNS_ENABLED", False))
        region = cfg.get("AWS_REGION", "us-east-1")
        topic_arn = (cfg.get("SNS_TOPIC_ARN") or "").strip()
        target_sms = (sms_number or cfg.get("SNS_DEFAULT_SMS") or "").strip()

        logs: list[NotificationLog] = []
        clean_subject = subject[:100]  # AWS SNS subject limit is 100 chars

        if not sns_enabled:
            recipient = topic_arn or target_sms or "Local SNS Simulation"
            log = NotificationLog(
                channel="sns_topic" if topic_arn else "system",
                recipient=recipient,
                subject=clean_subject,
                message=message,
                status="simulated",
            )
            db.session.add(log)
            logs.append(log)
            return logs

        try:
            client = cls._get_client(region)
        except Exception as exc:  # pragma: no cover - client init guard
            logger.exception("Failed to initialize boto3 SNS client")
            log = NotificationLog(
                channel="sns_topic",
                recipient=topic_arn or target_sms or "SNS",
                subject=clean_subject,
                message=message,
                status="failed",
                error_detail=str(exc)[:255],
            )
            db.session.add(log)
            logs.append(log)
            return logs

        if topic_arn:
            try:
                response = client.publish(
                    TopicArn=topic_arn,
                    Subject=clean_subject,
                    Message=message,
                )
                logs.append(
                    NotificationLog(
                        channel="sns_topic",
                        recipient=topic_arn,
                        subject=clean_subject,
                        message=message,
                        status="sent",
                        aws_message_id=response.get("MessageId", ""),
                    )
                )
            except (BotoCoreError, ClientError, Exception) as exc:
                logger.warning("SNS topic publish failed: %s", exc)
                logs.append(
                    NotificationLog(
                        channel="sns_topic",
                        recipient=topic_arn,
                        subject=clean_subject,
                        message=message,
                        status="failed",
                        error_detail=str(exc)[:255],
                    )
                )

        if target_sms:
            try:
                response = client.publish(
                    PhoneNumber=target_sms,
                    Message=f"{clean_subject}\n{message}"[:1400],
                )
                logs.append(
                    NotificationLog(
                        channel="sns_sms",
                        recipient=target_sms,
                        subject=clean_subject,
                        message=message,
                        status="sent",
                        aws_message_id=response.get("MessageId", ""),
                    )
                )
            except (BotoCoreError, ClientError, Exception) as exc:
                logger.warning("SNS SMS publish failed: %s", exc)
                logs.append(
                    NotificationLog(
                        channel="sns_sms",
                        recipient=target_sms,
                        subject=clean_subject,
                        message=message,
                        status="failed",
                        error_detail=str(exc)[:255],
                    )
                )

        if not topic_arn and not target_sms:
            logs.append(
                NotificationLog(
                    channel="system",
                    recipient="Unconfigured SNS Target",
                    subject=clean_subject,
                    message=message,
                    status="failed",
                    error_detail="SNS_ENABLED=true but neither SNS_TOPIC_ARN nor SNS_DEFAULT_SMS is set.",
                )
            )

        for entry in logs:
            db.session.add(entry)
        return logs

    @classmethod
    def send_low_stock_alert(
        cls,
        store: Store,
        product: Product,
        current_quantity: int,
        reorder_level: int,
    ) -> list[NotificationLog]:
        """Format and dispatch an automated low-stock alert."""
        severity = "OUT OF STOCK" if current_quantity <= 0 else "LOW STOCK"
        subject = f"[{severity}] {product.sku} at {store.code}"
        message = (
            f"RetailPulse Automated Inventory Alert\n"
            f"Status: {severity}\n"
            f"Store: {store.name} ({store.code}) - {store.city}\n"
            f"Product: {product.name} (SKU: {product.sku})\n"
            f"Current Quantity: {current_quantity} {product.unit}\n"
            f"Reorder Threshold: {reorder_level} {product.unit}\n"
            f"Supplier: {product.supplier.name if product.supplier else 'Unassigned'}\n"
            f"Action Required: Create or expedite a Purchase Order for replenishment."
        )
        return cls.publish_alert(subject=subject, message=message)

    @classmethod
    def subscribe_endpoint(cls, protocol: str, endpoint: str) -> tuple[bool, str]:
        """Subscribe an email address or E.164 phone number to the configured SNS topic."""
        cfg = current_app.config
        sns_enabled = bool(cfg.get("SNS_ENABLED", False))
        topic_arn = (cfg.get("SNS_TOPIC_ARN") or "").strip()
        region = cfg.get("AWS_REGION", "us-east-1")

        if protocol not in {"email", "sms"}:
            return False, "Protocol must be 'email' or 'sms'."
        if not endpoint.strip():
            return False, "Endpoint cannot be empty."

        if not sns_enabled or not topic_arn:
            db.session.add(
                NotificationLog(
                    channel=f"sns_{protocol}",
                    recipient=endpoint.strip(),
                    subject=f"SNS Subscription ({protocol.upper()})",
                    message=f"Simulated subscription request for {endpoint.strip()} (SNS_ENABLED={sns_enabled}).",
                    status="simulated",
                )
            )
            return True, (
                f"Recorded simulated {protocol.upper()} subscription for {endpoint.strip()} "
                "(enable SNS_ENABLED=true and set SNS_TOPIC_ARN in production)."
            )

        try:
            client = cls._get_client(region)
            resp = client.subscribe(
                TopicArn=topic_arn,
                Protocol=protocol,
                Endpoint=endpoint.strip(),
                ReturnSubscriptionArn=True,
            )
            sub_arn = resp.get("SubscriptionArn", "pending confirmation")
            db.session.add(
                NotificationLog(
                    channel=f"sns_{protocol}",
                    recipient=endpoint.strip(),
                    subject=f"SNS Subscription ({protocol.upper()})",
                    message=f"Subscribed {endpoint.strip()} to {topic_arn}",
                    status="sent",
                    aws_message_id=sub_arn[:120],
                )
            )
            return True, f"Subscription initiated ({sub_arn}). Check recipient to confirm if email."
        except (BotoCoreError, ClientError, Exception) as exc:
            db.session.add(
                NotificationLog(
                    channel=f"sns_{protocol}",
                    recipient=endpoint.strip(),
                    subject=f"SNS Subscription ({protocol.upper()})",
                    message=f"Failed subscription for {endpoint.strip()}",
                    status="failed",
                    error_detail=str(exc)[:255],
                )
            )
            return False, f"AWS SNS subscription failed: {exc}"
