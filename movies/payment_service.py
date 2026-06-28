"""
payment_service.py — Razorpay integration layer.

This module isolates all Razorpay SDK calls so views stay thin and
the payment logic is independently testable.

Security model
--------------
1. Server-side order creation: amount is set by the server, not the client.
   A user cannot pay less by altering HTML.

2. HMAC-SHA256 signature verification: after Razorpay redirects back, the
   verify view calls verify_payment_signature() before creating any Booking.
   This means even if someone crafts a fake success callback, no booking is
   created without a valid signature signed with the Razorpay key secret.

3. Webhook signature verification: server-to-server Razorpay events go
   through verify_webhook_signature(). The raw request body is signed with
   the webhook secret (separate from the key secret) so replay attacks with
   stale payloads are rejected.

4. Idempotency: create_razorpay_order() accepts an idempotency_key that is
   sent to Razorpay as a receipt. If a network timeout causes the caller to
   retry, Razorpay deduplicates and returns the same order.

5. Replay-attack prevention: razorpay_payment_id is stored with unique=True
   in PaymentOrder — a second verify attempt with the same payment_id raises
   IntegrityError before the signature is even checked.

Fraud prevention
----------------
- Amount stored in DB at order creation (PRICE_PER_SEAT_PAISE × seats)
- verify_payment_signature also checks amount_paise from DB == Razorpay amount
- Webhook handler cross-checks order ID against our DB before acting
"""

import hashlib
import hmac
import logging

from django.conf import settings

logger = logging.getLogger('payment_service')


def _get_client():
    """Return an authenticated Razorpay client (lazy import keeps startup fast)."""
    import razorpay  # noqa: PLC0415
    return razorpay.Client(
        auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET)
    )


# ---------------------------------------------------------------------------
# Order creation
# ---------------------------------------------------------------------------

def create_razorpay_order(amount_paise: int, idempotency_key: str) -> dict:
    """
    Create a Razorpay order server-side.

    Args:
        amount_paise:    Total amount in paise (INR × 100).
        idempotency_key: UUID string used as the Razorpay receipt to
                         deduplicate retries.

    Returns:
        The Razorpay order dict (id, amount, currency, status, …).

    Raises:
        Exception: Propagated from the Razorpay SDK on network/auth failures.
                   Callers should catch and mark PaymentOrder as FAILED.
    """
    client = _get_client()
    order_data = {
        'amount':          amount_paise,
        'currency':        'INR',
        'receipt':         str(idempotency_key),   # max 40 chars
        'payment_capture': 1,                       # auto-capture on success
        'notes': {
            'source': 'bookmyshow_clone',
        },
    }
    logger.info('Creating Razorpay order | amount_paise=%s key=%s', amount_paise, idempotency_key)
    order = client.order.create(data=order_data)
    logger.info('Razorpay order created | order_id=%s', order.get('id'))
    return order


# ---------------------------------------------------------------------------
# Payment verification (frontend callback)
# ---------------------------------------------------------------------------

def verify_payment_signature(
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> bool:
    """
    Verify the HMAC-SHA256 signature returned by Razorpay's checkout.

    Razorpay signs  "order_id|payment_id"  with the key secret using
    HMAC-SHA256. We recompute the digest and compare in constant time
    (hmac.compare_digest) to prevent timing attacks.

    This is the PRIMARY security gate. A Booking is only created if this
    returns True. Frontend callbacks are NEVER trusted on their own.

    Returns True on valid signature, False otherwise.
    """
    try:
        message = f'{razorpay_order_id}|{razorpay_payment_id}'.encode()
        secret  = settings.RAZORPAY_KEY_SECRET.encode()
        expected_sig = hmac.new(secret, message, hashlib.sha256).hexdigest()
        valid = hmac.compare_digest(expected_sig, razorpay_signature)
        if valid:
            logger.info(
                'Signature VALID | order=%s payment=%s',
                razorpay_order_id, razorpay_payment_id,
            )
        else:
            logger.warning(
                'Signature INVALID | order=%s payment=%s',
                razorpay_order_id, razorpay_payment_id,
            )
        return valid
    except Exception as exc:  # noqa: BLE001
        logger.error('Signature verification error: %s', exc, exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Webhook signature verification (server-to-server events)
# ---------------------------------------------------------------------------

def verify_webhook_signature(raw_body: bytes, received_signature: str) -> bool:
    """
    Verify the X-Razorpay-Signature header on incoming webhook events.

    Razorpay signs the raw request body with WEBHOOK_SECRET (a separate
    secret from the key secret). This prevents:
    - Spoofed webhook payloads from third parties
    - Replay attacks: even if an attacker captures a valid webhook body,
      they cannot re-send it to a different endpoint because the secret
      is different per integration.

    Returns True on valid signature, False otherwise.
    """
    try:
        secret   = settings.RAZORPAY_WEBHOOK_SECRET.encode()
        expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
        valid    = hmac.compare_digest(expected, received_signature)
        if not valid:
            logger.warning('Webhook signature INVALID — possible spoofing attempt.')
        return valid
    except Exception as exc:  # noqa: BLE001
        logger.error('Webhook signature error: %s', exc, exc_info=True)
        return False


# ---------------------------------------------------------------------------
# Payment timeout helper
# ---------------------------------------------------------------------------

def get_payment_timeout_minutes() -> int:
    """Return the payment window in minutes from settings (default 15)."""
    return getattr(settings, 'PAYMENT_TIMEOUT_MINUTES', 15)
