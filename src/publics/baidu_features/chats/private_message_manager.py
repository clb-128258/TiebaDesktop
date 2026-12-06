"""管理当前账号的私信服务与连接生命周期"""
import concurrent.futures
import threading

from publics import app_logger
from publics.baidu_features.chats.private_message_service import (
    PrivateMessageService,
)


class PrivateMessageManager:
    def __init__(self, on_messages):
        self.on_messages = on_messages
        self._service = None
        self._account_uid = 0
        self._generation = 0
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()

    def start(self, account):
        if not account or not account.uid:
            return False

        with self._lifecycle_lock:
            with self._lock:
                if (
                        self._service is not None
                        and self._account_uid == account.uid
                        and self._service.is_running()
                ):
                    return True
                service, self._service = self._service, None
                self._account_uid = 0
                self._generation += 1
                generation = self._generation
            if service is not None:
                if not self._stop_service(service, wait=True):
                    with self._lock:
                        self._service = service
                    return False

            service = PrivateMessageService(
                account,
                lambda messages: self._emit_if_active(
                    account.uid,
                    generation,
                    messages,
                ),
            )
            with self._lock:
                self._account_uid = account.uid
                self._service = service
            service.start()
        return True

    def stop(self, account_uid=None, wait=True):
        with self._lifecycle_lock:
            with self._lock:
                if (
                        account_uid is not None
                        and (
                            self._service is None
                            or int(account_uid) != self._service.account.uid
                        )
                ):
                    return
                service, self._service = self._service, None
                self._account_uid = 0
                self._generation += 1
            if service is not None:
                if not self._stop_service(service, wait):
                    with self._lock:
                        self._service = service

    @property
    def is_running(self):
        with self._lock:
            return bool(
                self._service is not None
                and self._account_uid == self._service.account.uid
                and self._service.is_running()
            )

    def get_unread_count(self, account):
        if account is None:
            return 0
        with self._lock:
            service = self._service
            if service is None or self._account_uid != account.uid:
                return 0
            return service.store.total_unread()

    def send_message(self, account, peer_user_id, content):
        with self._lifecycle_lock:
            if not self.start(account):
                return _failed_future('当前账号的私信连接尚未建立')
            with self._lock:
                return self._service.send_message(peer_user_id, content)

    def mark_read(self, account, peer_user_id):
        with self._lifecycle_lock:
            if self.start(account):
                with self._lock:
                    service = self._service
                service.mark_read(peer_user_id)

    def _stop_service(self, service, wait):
        stopped = service.stop(wait=wait)
        if wait and not stopped:
            app_logger.log_WARN(
                f'[private message] service for account {service.account.uid} '
                'did not stop in time'
            )
        return stopped

    def _emit_if_active(self, account_uid, generation, messages):
        with self._lock:
            active = (
                account_uid == self._account_uid
                and generation == self._generation
            )
        if active:
            self.on_messages(messages)


def _failed_future(message):
    future = concurrent.futures.Future()
    future.set_exception(RuntimeError(message))
    return future
