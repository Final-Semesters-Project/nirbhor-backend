import asyncio
from typing import Any, cast
from uuid import UUID
from firebase_admin import messaging
from loguru import logger
from sqlalchemy import delete
from sqlalchemy.engine import CursorResult
from app.db.session import AsyncSessionLocal
from app.models.fcm_token import FCMToken
from app.models.user_model import Role
from app.repositories.booking_repository import BookingFollowupData

STALE_TOKEN_ERRORS = (messaging.UnregisteredError,
                      messaging.SenderIdMismatchError)


class NotificationService:

    @staticmethod
    async def _send(message: messaging.Message) -> bool:
        """
        Sends a Firebase message without blocking the event loop.

        messaging.send() is a synchronous blocking HTTP call.
        run_in_executor() moves it to a thread pool, releasing the
        event loop while waiting for the FCM HTTP response.

        All public methods call this instead of messaging.send() directly.

        returns True when FCM accepted the message, False otherwise
        (callers that ignore the result keep working exactly as before).
        """
        loop = asyncio.get_event_loop()
        try:
            await loop.run_in_executor(None, messaging.send, message)
            return True
        except STALE_TOKEN_ERRORS:
            # Token is stale — app was uninstalled or token rotated
            # Logged here; callers don't need to handle this case
            logger.warning("Stale FCM token — deleting it")

            if message.token:
                await NotificationService._delete_stale_tokens([message.token])
            return False
        except Exception as e:
            logger.opt(exception=e).error("FCM send failed")
            return False

    # ── Booking followup ──────────────────────────────────────────────────────

    @staticmethod
    async def send_booking_followup(
        data: BookingFollowupData,
        attempt: int,
    ) -> None:
        """
        2-hour and 24-hour follow-up: 'Did you hire [provider]?'

        Why data-only (no notification block)?
        The notification text needs localization. The OS shows the `notification`
        block immediately without running app code. By using `data` only,
        the Flutter app handles display using its own locale setting.

        Flutter side: onBackgroundMessage reads data['type'] == 'BOOKING_FOLLOWUP'
        and shows a flutter_local_notifications notification in the correct language.

        Why not skip if no FCM token?
        We log and return cleanly. The seeker will still see the status when
        they
        """

        if not data.fcm_token:
            logger.warning(
                f"No FCM token for {data.seeker_id}, "
                f"Skipping booking followup for {data.booking_id}"
            )
            return

        # Pick the correct language for the visible notification text
        title = "বুকিং আপডেট" if data.preferred_lang == "bn" else "Booking Update"
        body = (
            f"আপনি কি {data.provider_name_bn} কে নিয়োগ করেছেন?"
            if data.preferred_lang == "bn"
            else f"Did you hire {data.provider_name_en}?"
        )

        await NotificationService._send(
            message=messaging.Message(
                token=data.fcm_token,
                data={
                    "type": "BOOKING_FOLLOWUP",
                    "booking_id": str(data.booking_id),
                    "attempt": str(attempt),
                    # send both language, flutter picks the correct one
                    "provider_name_en": data.provider_name_en,
                    "provider_name_bn": data.provider_name_bn,

                    # send preferred_lang as a hint for Flutter
                    "preferred_lang": data.preferred_lang,
                },
                # Minimal notification block as iOS background fallback
                # Flutter overrides this when app is in foreground/background
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                android=messaging.AndroidConfig(priority="high"),
                apns=messaging.APNSConfig(headers={"apns-priority": "10"}),
            ))
        logger.info(
            f"Booking followup FCM sent: booking={data.booking_id} attempt={attempt} seeker={data.seeker_id}")

    # ── Completion prompt ─────────────────────────────────────────────────────

    @staticmethod
    async def send_completion_prompt(
        data: BookingFollowupData,
    ) -> None:
        """'Your job with [provider] should be done. Tap to review!'"""
        if not data.fcm_token:
            logger.warning(
                f"No FCM token for {data.seeker_id}, "
                f"Skipping completion prompt for booking: {data.booking_id}"
            )
            return

        # Pick the correct language for the visible notification text
        title = "কাজ সম্পন্ন?" if data.preferred_lang == "bn" else "Job Done?"
        body = (
            f"{data.provider_name_bn} এর সাথে কাজ শেষ? রিভিউ দিন।"
            if data.preferred_lang == "bn"
            else f"Was your job with {data.provider_name_en} completed? Tap to review."
        )

        await NotificationService._send(
            message=messaging.Message(
                token=data.fcm_token,
                data={
                    "type": "COMPLETION_PROMPT",
                    "booking_id": str(data.booking_id),
                    "provider_name_en": data.provider_name_en,
                    "provider_name_bn": data.provider_name_bn,

                    # send preferred_lang as a hint for Flutter
                    "preferred_lang": data.preferred_lang,
                },
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                android=messaging.AndroidConfig(priority="normal"),
                apns=messaging.APNSConfig(headers={"apns-priority": "5"}),
            ))

        logger.info(
            f"Completion prompt FCM sent: booking={data.booking_id} seeker={data.seeker_id}")

    # ── Broadcast expired ─────────────────────────────────────────────────────

    @staticmethod
    async def send_broadcast_expired(seeker_fcm_token: str, preferred_lang: str) -> None:
        """'No one responded. Please try a manual search.'"""
        if not seeker_fcm_token:
            return

        # Pick the correct language for the visible notification text
        title = "কোনো সাড়া নেই" if preferred_lang == "bn" else "No one responded"
        body = (
            "কেউ সাড়া দেননি। ম্যানুয়াল অনুসন্ধান করুন।"
            if preferred_lang == "bn"
            else "No one responded. Try manual search."
        )

        await NotificationService._send(
            message=messaging.Message(
                token=seeker_fcm_token,
                data={
                    "type": "BROADCAST_EXPIRED",
                    "preferred_lang": preferred_lang
                },
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                android=messaging.AndroidConfig(priority="high"),
                apns=messaging.APNSConfig(headers={"apns-priority": "10"}),
            )
        )
        logger.info(f"Broadcast expired FCM sent: {seeker_fcm_token}")

    # ── Broadcast claimed (called from request handler) ───────────────────────

    @staticmethod
    async def send_broadcast_claimed_to_seeker(
        seeker_fcm_tokens: list[str],
        provider_name_en: str,
        provider_name_bn: str,
        preferred_lang: str,
    ) -> None:
        """
        Called from urgent_service.claim_broadcast() during an HTTP request.
        FCM sends are synchronous, so run them in an executor to avoid
        blocking the event loop.
        """
        if not seeker_fcm_tokens:
            return

        title = "প্রোভাইডার পাওয়া গেছে!" if preferred_lang == "bn" else "Provider Found!"
        body = (
            f"{provider_name_bn} আপনার অনুরোধ গ্রহণ করেছেন।"
            if preferred_lang == "bn"
            else f"{provider_name_en} accepted your request."
        )

        message = messaging.MulticastMessage(
            tokens=seeker_fcm_tokens,
            data={
                "type": "BROADCAST_CLAIMED",
                "provider_name_en": provider_name_en,
                "provider_name_bn": provider_name_bn,
                "preferred_lang": preferred_lang,
            },
            notification=messaging.Notification(title=title, body=body),
            android=messaging.AndroidConfig(priority="high"),
            apns=messaging.APNSConfig(headers={"apns-priority": "10"}),
        )
        loop = asyncio.get_running_loop()
        try:
            response = await loop.run_in_executor(
                None,
                messaging.send_each_for_multicast,
                message,
            )
            logger.info(
                f"Broadcast claimed FCM: {response.success_count} sent, "
                f"{response.failure_count} failed out of {len(seeker_fcm_tokens)} tokens"
            )
            for index, send_response in enumerate(response.responses):
                if not send_response.success:
                    logger.warning(
                        f"Broadcast claimed FCM failed for seeker token "
                        f"index {index}: {send_response.exception}"
                    )
        except Exception as e:
            logger.opt(exception=e).error(
                "Broadcast claimed FCM send failed"
            )

    @staticmethod
    async def send_broadcast_cancelled_to_seeker(
        seeker_fcm_tokens: list[str],
        provider_name_en: str,
        provider_name_bn: str,
        preferred_lang: str,
        broadcast_id: UUID,
    ) -> None:
        """Tells the seeker their accepted urgent job was cancelled so they can request again."""
        if not seeker_fcm_tokens:
            return

        title = "প্রোভাইডার জরুরী কাজ বাতিল করেছেন" if preferred_lang == "bn" else "Provider cancelled urgent job"
        body = (f"{provider_name_bn} আসতে পারছেন না। অনুগ্রহ করে নতুন জরুরি অনুরোধ পাঠান।" if preferred_lang == "bn"
                else f"{provider_name_en} can no longer come. Please send a new urgent request.")
        message = messaging.MulticastMessage(
            tokens=seeker_fcm_tokens,
            data={
                "type": "BROADCAST_CANCELLED_BY_PROVIDER",
                "broadcast_id": str(broadcast_id),
                "provider_name_en": provider_name_en,
                "provider_name_bn": provider_name_bn,
                "preferred_lang": preferred_lang,
            },
            notification=messaging.Notification(title=title, body=body),
            android=messaging.AndroidConfig(priority="high"),
            apns=messaging.APNSConfig(headers={"apns-priority": "10"}),
        )
        loop = asyncio.get_running_loop()
        try:
            response = await loop.run_in_executor(
                None,
                messaging.send_each_for_multicast,
                message,
            )
            logger.info(
                f"Broadcast {broadcast_id} cancelled FCM: "
                f"{response.success_count} sent, "
                f"{response.failure_count} failed out of {len(seeker_fcm_tokens)} tokens"
            )
            for index, send_response in enumerate(response.responses):
                if not send_response.success:
                    logger.warning(
                        f"Broadcast {broadcast_id} cancellation FCM failed "
                        f"for seeker token index {index}: "
                        f"{send_response.exception}"
                    )
        except Exception as e:
            logger.opt(exception=e).error(
                f"Broadcast {broadcast_id} cancellation FCM send failed"
            )

    @staticmethod
    async def send_broadcast_completed(
        fcm_token: str,
        other_party_name_en: str,
        other_party_name_bn: str,
        preferred_lang: str,
        broadcast_id: UUID,
        recipient_role: Role
    ) -> None:
        if not fcm_token:
            return

        seeker_notification_body = (
            f"{other_party_name_en} marked your urgent job as completed." if preferred_lang == "en" else f"{other_party_name_bn} আপনার জরুরি কাজটি সম্পন্ন হিসেবে চিহ্নিত করেছে।"
        )

        provider_notification_body = (
            f"{other_party_name_en} marked your urgent job as completed." if preferred_lang == "en" else f"{other_party_name_bn} তার সাথে আপনার জরুরি কাজটি সম্পন্ন হিসেবে চিহ্নিত করেছে।"
        )

        title = "জরুরী কাজ সম্পন্ন" if preferred_lang == "bn" else "Urgent job completed"
        body = seeker_notification_body if recipient_role == Role.SEEKER else provider_notification_body

        await NotificationService._send(
            message=messaging.Message(
                token=fcm_token,
                data={
                    "type": "BROADCAST_COMPLETED",
                    "broadcast_id": str(broadcast_id),
                    "other_party_name_en": other_party_name_en or "",
                    "other_party_name_bn": other_party_name_bn or "",
                    "preferred_lang": preferred_lang,
                },
                notification=messaging.Notification(title=title, body=body),
            ))
        logger.info(f"Broadcast {broadcast_id}: completed push sent")

    # ── Urgent broadcast (called from request handler) ────────────────────────

    @staticmethod
    async def send_urgent_broadcast_to_providers(
        recipients: list[tuple[str, str]],
        broadcast_id: UUID,
        skill_name_en: str,
        skill_name_bn: str,
    ) -> None:
        """
        Send high-priority FCM grouped by providers' preferred language.
        Multicast messages share one notification payload, so each language
        needs its own multicast send.
        """
        if not recipients:
            return

        tokens_by_language: dict[str, list[str]] = {"bn": [], "en": []}
        for token, preferred_lang in recipients:
            language = "bn" if preferred_lang == "bn" else "en"
            tokens_by_language[language].append(token)

        loop = asyncio.get_event_loop()
        for preferred_lang, tokens in tokens_by_language.items():
            if not tokens:
                continue

            title = "জরুরি কাজ!" if preferred_lang == "bn" else "Urgent Job!"
            body = (
                f"{skill_name_bn} দরকার। এখনই গ্রহণ করুন। "
                if preferred_lang == "bn"
                else f"{skill_name_en} is Needed urgently. Tap to accept."
            )

            message = messaging.MulticastMessage(
                tokens=tokens,
                data={
                    "type": "URGENT_BROADCAST",
                    "broadcast_id": str(broadcast_id),
                    "skill_name_en": skill_name_en,
                    "skill_name_bn": skill_name_bn,
                    "preferred_lang": preferred_lang,
                },
                notification=messaging.Notification(title=title, body=body),
                android=messaging.AndroidConfig(priority="high"),
                apns=messaging.APNSConfig(headers={"apns-priority": "10"}),
            )
            try:
                response = await loop.run_in_executor(
                    None,
                    messaging.send_each_for_multicast,
                    message,
                )
                logger.info(
                    f"Urgent broadcast FCM ({preferred_lang}): "
                    f"{response.success_count} sent, "
                    f"{response.failure_count} failed out of {len(tokens)} tokens"
                )
                stale = [
                    token for token, r in zip(tokens, response.responses)
                    if not r.success and isinstance(r.exception, STALE_TOKEN_ERRORS)
                ]
                await NotificationService._delete_stale_tokens(stale)
            except Exception as e:
                logger.error(
                    f"Urgent broadcast FCM failed ({preferred_lang}): {e}"
                )

    # ── Verification approved (called from request handler) ───────────────────
    @staticmethod
    async def send_verification_approved(
        provider_fcm_token: str,
        preferred_lang: str
    ) -> None:
        """Called from admin_service.handle_verification() during an HTTP request."""
        if not provider_fcm_token:
            return

        title = "যাচাইকরণ সম্পন্ন!" if preferred_lang == "bn" else "Verified!"
        body = (
            "আপনার অ্যাকাউন্ট যাচাইকরণ সম্পন্ন হয়েছে।"
            if preferred_lang == "bn"
            else "Your account is now verified."
        )

        await NotificationService._send(
            message=messaging.Message(
                token=provider_fcm_token,
                data={
                    "type": "VERIFICATION_APPROVED",
                    "preferred_lang": preferred_lang
                },
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                android=messaging.AndroidConfig(priority="normal"),
                apns=messaging.APNSConfig(headers={"apns-priority": "5"}),
            ))
        logger.info(f"Verification approved FCM sent to: {provider_fcm_token}")

    @staticmethod
    async def send_verification_rejected(
        provider_fcm_token: str,
        preferred_lang: str,
        reason: str | None
    ) -> None:
        """Called from admin_service.handle_verification() during an HTTP request."""
        if not provider_fcm_token:
            return

        title = "যাচাইকরণ প্রত্যাখ্যাত!" if preferred_lang == "bn" else "Verification Rejected!"
        body = (
            f"আপনার অ্যাকাউন্ট যাচাইকরণ প্রত্যাখ্যান করা হয়েছে। কারণ: {reason}। পুনরায় আপনার সঠিক তথ্য প্রদান করুন।"
            if preferred_lang == "bn"
            else f"Your account verification was rejected. Reason: {reason}. Please provide the correct information."
        )

        await NotificationService._send(
            message=messaging.Message(
                token=provider_fcm_token,
                data={
                    "type": "VERIFICATION_REJECTED",
                    "preferred_lang": preferred_lang
                },
                notification=messaging.Notification(
                    title=title,
                    body=body,
                ),
                android=messaging.AndroidConfig(priority="normal"),
                apns=messaging.APNSConfig(headers={"apns-priority": "5"}),
            ))
        logger.info(f"Verification rejected FCM sent to: {provider_fcm_token}")

    @staticmethod
    async def send_stay_visible_ping(
        fcm_token: str,
        preferred_lang: str,
        provider_id: UUID,
    ) -> bool:
        """
        'Seekers are looking for workers in your area! Tap to confirm you are still available.'

        No special API call is needed when the provider taps it: opening the app makes an authenticated
        request, and the last_active_at middleware (6-hour throttle) refreshes the timestamp.
        Returns True if FCM accepted the message (the job then records the ping time).
        """
        bn = preferred_lang == "bn"
        title = "এখনও কাজের জন্য প্রস্তুত?" if bn else "Still available for work?"
        body = (
            "আপনার এলাকায় গ্রাহকরা কর্মী খুঁজছেন! আপনি এখনও প্রস্তুত থাকলে এখানে ট্যাপ করুন।"
            if bn
            else "Seekers are looking for workers in your area! Tap here to confirm you are still available."
        )
        sent = await NotificationService._send(
            message=messaging.Message(
                token=fcm_token,
                data={
                    "type": "STAY_VISIBLE",
                    "preferred_lang": "bn" if bn else "en",
                },
                notification=messaging.Notification(title=title, body=body),
                # not urgent: normal priority saves battery
                android=messaging.AndroidConfig(priority="normal"),
            )
        )
        if sent:
            logger.info(f"Stay-visible ping sent to provider {provider_id}")
        return sent

    @staticmethod
    async def _delete_stale_tokens(tokens: list[str]) -> None:
        """
        removes FCM tokens that Firebase reported as dead.
        Uses its OWN database session, so it can never interfere with the caller's transaction.
        Never raises: a failed cleanup must not break the notification flow.
        """
        if not tokens:
            return
        try:
            async with AsyncSessionLocal() as db:
                # result = await db.execute(delete(FCMToken).where(FCMToken.token.in_(tokens)))
                result = cast(
                    "CursorResult[Any]",
                    await db.execute(delete(FCMToken).where(FCMToken.token.in_(tokens))),
                )
                await db.commit()
            logger.info(f"Removed {result.rowcount} stale FCM token(s)")
        except Exception as e:
            logger.opt(exception=e).error("Could not delete stale FCM tokens")
