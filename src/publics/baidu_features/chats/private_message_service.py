"""
单个账号的私信长连接服务
"""
import asyncio
import concurrent.futures
import threading
import time

from publics import app_logger
from publics.baidu_features.chats.tieba_message_apis import TiebaMessageClient
from publics.baidu_features.chats.network.tieba_message_protocol import (
    GROUP_TYPE_PRIVATE_MSG,
    MSG_TYPE_READED,
)

from publics.baidu_features.chats.structs.models import ChatMessage, ChatSessionType, PRIVATE_INVALID_MSG_TYPES
from publics.baidu_features.chats.structs.chatroom_data_parser import json_value


class PrivateMessageService:
    """
    私信 WebSocket 连接服务
    """

    PERIODIC_SYNC_INTERVAL = 360

    def __init__(self, account, on_messages):
        self.account = account
        from publics.baidu_features.chats.storage import ChatStore

        self.store = ChatStore(account.uid)
        self.on_messages = on_messages
        self._thread = None
        self._loop = None
        self._client = None
        self._main_task = None
        self._stop_event = threading.Event()
        self._latest_incoming = {}
        self._start_synced_groups = set()
        self._initial_sync_done = False

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._thread_main,
            name=f'private-message-{getattr(self.account, "uid", 0)}',
            daemon=True,
        )
        try:
            self._thread.start()
        except Exception:
            self._thread = None
            self.store.close()
            raise

    def request_stop(self):
        """请求后台连接尽快关闭，但不等待线程退出。"""
        self._stop_event.set()
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._shutdown(), loop)
            except Exception:
                pass

    def stop(self, wait=True, timeout=3):
        self.request_stop()
        if not wait:
            return False
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                return False
        self._thread = None
        self._loop = None
        return True

    def is_running(self):
        return self._thread is not None and self._thread.is_alive()

    def send_message(self, peer_user_id, content):
        future = concurrent.futures.Future()
        loop = self._loop
        if loop is None or not loop.is_running() or self._client is None:
            future.set_exception(RuntimeError('私信连接尚未建立'))
            return future

        async def send():
            result = await self._client.send_msg(int(peer_user_id), str(content))
            timestamp = int(time.time())
            message = ChatMessage(
                session_type=ChatSessionType.PRIVATE,
                session_key=f'private:{int(peer_user_id)}',
                message_id=int(result.msg_id),
                sender_id=self._client.user_id,
                sender_name=self._client.user_name,
                sender_portrait=self._client.portrait,
                msg_type=1,
                text=str(content),
                timestamp=timestamp,
                is_read=False,
                notify=False,
            )
            if self.store.save_message(
                    peer_user_id,
                    '',
                    '',
                    message,
                    group_id=result.group_id,
            ):
                if result.group_id:
                    self.store.set_group_peer(
                        result.group_id,
                        peer_user_id,
                    )
                self.on_messages([message])
            return result

        asyncio.run_coroutine_threadsafe(send(), loop).add_done_callback(
            lambda done: _forward_future(done, future)
        )
        return future

    def mark_read(self, peer_user_id):
        self.store.mark_read(peer_user_id)
        loop = self._loop
        message = self._latest_incoming.get(int(peer_user_id))
        if (
                loop is None
                or not loop.is_running()
                or self._client is None
                or message is None
        ):
            return

        async def report_read():
            await self._client.set_msg_readed(
                message,
                group_id=self.store.get_peer_group(peer_user_id),
            )

        try:
            asyncio.run_coroutine_threadsafe(report_read(), loop)
        except RuntimeError:
            pass

    def _thread_main(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            self._main_task = loop.create_task(self._run())
            loop.run_until_complete(self._main_task)
        except asyncio.CancelledError:
            pass
        except Exception as error:
            if not self._stop_event.is_set():
                app_logger.log_exception(error)
        finally:
            try:
                if self._client is not None:
                    loop.run_until_complete(self._client.close())
                    self._client = None
            except Exception as error:
                app_logger.log_exception(error)
            finally:
                self.store.close()
                self._main_task = None
                loop.close()

    async def _shutdown(self):
        self._stop_event.set()
        if self._main_task is not None and not self._main_task.done():
            self._main_task.cancel()

    async def _run(self):
        while not self._stop_event.is_set():
            try:
                if self._client is None:
                    self._client = TiebaMessageClient(self.account.aiotieba_account)
                    await self._client.start(private=True, chatroom=False)

                await self._pull_messages(
                    notify=self._initial_sync_done,
                    get_type=2 if self._initial_sync_done else 3,
                )
                self._initial_sync_done = True
                await self._wait_for_update()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if self._stop_event.is_set():
                    break
                app_logger.log_exception(error)
                if self._client is not None:
                    await self._client.close()
                    self._client = None
                await asyncio.sleep(5)

    async def _wait_for_update(self):
        notification_queue = self._client.get_private_notification_queue()
        message_queue = self._client.get_private_message_queue()

        notification_task = asyncio.create_task(notification_queue.get())
        message_task = asyncio.create_task(message_queue.get())

        tasks = (notification_task, message_task)
        try:
            # 等待ws推送
            done, _ = await asyncio.wait(
                tasks,
                timeout=self.PERIODIC_SYNC_INTERVAL,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if not done:
            return

        if message_task in done:
            groups = message_task.result()
            self._save_groups(groups, notify=True)
        if notification_task not in done:
            return

        notices = notification_task.result()
        group_ids = list(dict.fromkeys(
            int(notice['group_id'])
            for notice in notices
            if int(notice.get('group_type', 0)) == GROUP_TYPE_PRIVATE_MSG
        ))
        if not group_ids:
            return

        groups = await self._client.get_group_msg(
            group_ids,
            get_type=1,
        )
        self._save_groups(groups, notify=True)

    async def _pull_messages(self, notify, get_type=1):
        group_ids = self._client.private_group_ids
        if not group_ids:
            return
        if not notify:
            groups = await self._client.get_group_msg(
                group_ids,
                from_start=True,
                get_type=get_type,
            )
            self._start_synced_groups.update(group_ids)
            self._save_groups(groups, notify=False)
            return

        peer_unknown_groups = [
            group_id for group_id in group_ids
            if (
                    self.store.get_group_peer(group_id) is None
                    and group_id not in self._start_synced_groups
            )
        ]
        if peer_unknown_groups:
            groups = await self._client.get_group_msg(
                peer_unknown_groups,
                from_start=True,
                get_type=get_type,
            )
            self._start_synced_groups.update(peer_unknown_groups)
            self._save_groups(groups, notify=True)
        groups = await self._client.get_group_msg(
            group_ids,
            get_type=get_type,
        )
        self._save_groups(groups, notify=True)

    def _save_groups(self, groups, notify):
        newly_received = []
        for group in groups:
            group_id = int(group.group_id)
            peer_info = self.store.get_group_peer(group_id) or {}
            peer_user_id = int(peer_info.get('peer_user_id', 0) or 0)
            peer_name = str(peer_info.get('user_name', '') or '')
            peer_portrait = str(peer_info.get('portrait', '') or '')

            for message in group.messages:
                sender_id = int(message.user.user_id)
                if sender_id and sender_id != self._client.user_id:
                    peer_user_id = sender_id
                    peer_name = message.user.user_name or peer_name
                    peer_portrait = message.user.portrait or peer_portrait

            if peer_user_id:
                self.store.set_group_peer(
                    group_id,
                    peer_user_id,
                    peer_name,
                    peer_portrait,
                )

            for message in group.messages:
                if message.msg_type == MSG_TYPE_READED:
                    content = json_value(message.content, {})
                    if content.get('eventId') == 22001:
                        read_msg_id = int(
                            content.get('eventParam', {}).get('readMsgId', 0)
                            or 0
                        )
                        newly_received.extend(
                            self.store.mark_outgoing_read(
                                int(message.user.user_id),
                                read_msg_id,
                            )
                        )
                    continue
                if not peer_user_id:
                    continue
                if message.msg_type in PRIVATE_INVALID_MSG_TYPES:
                    continue

                sender_id = int(message.user.user_id)
                direction = 'out' if sender_id == self._client.user_id else 'in'

                chat_message = message.to_normal_msg()
                inserted = self.store.save_message(
                    peer_user_id,
                    peer_name,
                    peer_portrait,
                    chat_message,
                    group_id=group_id,
                )
                if direction == 'in':
                    self._latest_incoming[peer_user_id] = message
                if inserted:
                    newly_received.append(chat_message)

        if newly_received:
            self.on_messages(newly_received)


class PrivateMessageManager:
    """
    管理当前账号的私信连接生命周期\n
    即维护单个账号 PrivateMessageService 的生命周期
    """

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


def _forward_future(source_future, target_future):
    try:
        target_future.set_result(source_future.result())
    except Exception as error:
        target_future.set_exception(error)
