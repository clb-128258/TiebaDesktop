import asyncio
import platform
import queue
import subprocess
import time
import yarl

import pyperclip
import aiotieba
import requests

from PyQt5.QtGui import QImage
from PyQt5.QtCore import QObject, pyqtSignal

import consts
from publics import request_mgr, toasting, profile_mgr, qt_image, account_mgr
from publics.funcs import start_background_thread, system_has_network, open_url_in_browser, cut_string, \
    large_num_to_string, make_thread_content
import publics.app_logger as logging


def download_toast_icon(link, need_round_cover=True):
    """下载通知缓存图标"""

    timestr = str(time.time() * (10 ** 6))
    cache_path = f'{consts.datapath}/image_caches/ToastNotifyImageCache_{timestr}.png'
    icon_response = requests.get(link, headers=request_mgr.header)
    if icon_response.content and icon_response.status_code == 200:
        image = QImage()
        image.setDevicePixelRatio(qt_image.get_screen_ratio())
        image.loadFromData(icon_response.content)

        if need_round_cover:
            image = qt_image.add_round_cover(image, 400 if max(image.width(), image.height()) >= 400 else -1)
            image.setDevicePixelRatio(qt_image.get_screen_ratio())

        image.save(cache_path)

    return cache_path


class UnreadMessageType:
    """未读消息数类型"""
    BOOKMARK = "bookmark"  # 收藏
    TOTAL_COUNT = "count"  # 总通知数量
    NEW_FANS = "fans"  # 新粉丝
    REPLY = "replyme"  # 回复我的
    AT = "atme"  # @我的
    AGREE = "agree"  # 点赞我的
    PRIVATE = 'private'  # 私信


class ClipboardSyncer(QObject):
    """
    用于轮询剪切板并处理跳转的类
    """
    clipboardActived = pyqtSignal(str)

    def __init__(self):
        super().__init__()

        self.latest_cbtext = ''
        self.tb_rule_index = {'thread': ['tieba_thread://[value]',
                                         lambda link: link.split('?')[0].split('/')[-1],
                                         'thread'],
                              'user': ['user://[value]',
                                       lambda link: yarl.URL(link).query.get('id'),
                                       'user'],
                              'user_mobile': ['user://[value]',
                                              lambda link: self.get_tb_data('user_tbid', link.split('#')[1]),
                                              'user'],
                              'forum': ['tieba_forum_namely://[value]',
                                        lambda link: yarl.URL(link).query.get('kw'),
                                        'forum']}
        self.tb_match_rule = {
            f'{request_mgr.SCHEME_HTTPS}{request_mgr.TIEBA_WEB_HOST}/p/': self.tb_rule_index['thread'],
            f'{request_mgr.SCHEME_HTTPS}{request_mgr.TIEBA_WEB_HOST}/home/main?': self.tb_rule_index['user'],
            f'{request_mgr.SCHEME_HTTPS}{request_mgr.TIEBA_WEB_HOST}/f?': self.tb_rule_index['forum'],
            f'{request_mgr.SCHEME_HTTP}{request_mgr.TIEBA_WEB_HOST}/p/': self.tb_rule_index['thread'],
            f'{request_mgr.SCHEME_HTTP}{request_mgr.TIEBA_WEB_HOST}/home/main?': self.tb_rule_index['user'],
            f'{request_mgr.SCHEME_HTTP}{request_mgr.TIEBA_WEB_HOST}/f?': self.tb_rule_index['forum'],
            '[end]#整段复制后打开贴吧即可找到Ta': self.tb_rule_index['user_mobile']  # 添加前缀`[end]`则为末尾匹配，否则是前缀匹配
        }

        self.clipboardActived.connect(open_url_in_browser)
        self.cboard_loop_thread = start_background_thread(self.cboard_looper)

    def get_tb_data(self, type_, value):
        """
        获取贴吧相关信息的显示字符串

        Notes:
            当 type_ 为 user_tbid 时，只会返回对应用户的portrait，而不是完整信息

        Return:
            除 type_==user_tbid 情况之外, 返回 title, text, icon, poster_image
        """

        async def func():
            async with aiotieba.Client(profile_mgr.current_bduss, profile_mgr.current_stoken, proxy=True) as client:
                if type_ == 'thread':
                    original_data = await client.get_posts(int(value))
                    img_src = original_data.thread.contents.imgs[0].src if original_data.thread.contents.imgs else ''
                    return (f'{cut_string(original_data.thread.title, 15)} '
                            f'[{original_data.forum.fname}吧]'), cut_string(
                        make_thread_content(original_data.thread.contents.objs, True),
                        40), '', img_src
                elif type_ == 'user':
                    original_data = await client.get_user_info(value)
                    portrait_link = f'http://tb.himg.baidu.com/sys/portrait/item/{original_data.portrait}'
                    user_desp = cut_string(original_data.sign,
                                           40) if original_data.sign else (
                        f'发贴 {large_num_to_string(original_data.post_num)} | '
                        f'获赞 {large_num_to_string(original_data.agree_num)} | '
                        f'吧龄 {original_data.age} 年')
                    return original_data.nick_name_new, user_desp, portrait_link, ''
                elif type_ == 'forum':
                    original_data = await client.get_forum(value)
                    return (f'{original_data.fname}吧',
                            cut_string(original_data.slogan, 40),
                            original_data.small_avatar, original_data.background_image_url)
                elif type_ == 'user_tbid':
                    original_data = await client.tieba_uid2user_info(int(value))
                    return original_data.portrait

        def start_async():
            new_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(new_loop)
            return asyncio.run(func())

        return start_async()

    def save_toast_settings(self, ntype):
        profile_mgr.local_config["notify_settings"][ntype] = False
        profile_mgr.save_local_config()

    def show_msg(self, title, text, icon, url, poster):
        toasting.showMessage(title,
                             text,
                             icon=icon,
                             buttons=[toasting.Button('打开页面',
                                                      lambda: self.clipboardActived.emit(url)),
                                      toasting.Button('关闭此类通知',
                                                      lambda: self.save_toast_settings('enable_clipboard_notify'))],
                             callback=lambda: self.clipboardActived.emit(url),
                             topicon=poster,
                             group='clipboardMonitorResult',
                             lowerText='来自剪切板的内容')

    def query_cboard(self):
        """执行一次对剪切板的查询"""
        cb_text = pyperclip.paste()
        if cb_text == self.latest_cbtext:
            return

        self.latest_cbtext = cb_text
        for k, v in self.tb_match_rule.items():
            is_startswith = cb_text.startswith(k) if not k.startswith('[end]') else cb_text.endswith(k[5:])
            if is_startswith and (value := v[1](cb_text)):
                internal_link = v[0].replace('[value]', value)
                title, text, icon, poster_img = self.get_tb_data(v[2], value)
                icon_cache_path = download_toast_icon(icon) if icon else ''
                poster_cache_path = download_toast_icon(poster_img, need_round_cover=False) if poster_img else ''

                self.show_msg(title, text, icon_cache_path, internal_link, poster_cache_path)
                break

    def cboard_looper(self):
        """剪切板轮询器"""
        while True:
            try:
                if profile_mgr.local_config["notify_settings"]["enable_clipboard_notify"]:
                    self.query_cboard()
            except KeyError:  # 忽略 KeyError
                pass
            except Exception as e:
                logging.log_exception(e)
            finally:
                time.sleep(2)


class TiebaMsgSyncer(QObject):
    """
    贴吧用户状态同步器

    Args:
        bduss (str): 该用户的bduss
        stoken (str): 该用户的stoken

    Notes:
        该同步器可以在后台同步互动消息，网络状态，维护私信长连接等
    """

    noticeCountChanged = pyqtSignal()
    activeWindow = pyqtSignal()
    privateSessionActivated = pyqtSignal(int)
    privateMessagesReceived = pyqtSignal(object)

    def __init__(self, bduss: str = "", stoken: str = ""):
        super().__init__()

        self.account_obj = None
        self.bduss = ''
        self.stoken = ''
        self.unread_msg_counts = {}
        self.is_running = False
        self.latest_count = -1
        self.latest_notify_text = ''
        self.event_queue = queue.Queue()
        self.sync_thread = None

        from publics.baidu_features.chats.private_message_manager import (
            PrivateMessageManager,
        )
        self.private_message_manager = PrivateMessageManager(
            self.privateMessagesReceived.emit
        )
        self.privateMessagesReceived.connect(self.on_private_messages)
        account_mgr.GlobalAccountContainer.get_current_manager().accountSwitched.connect(
            self._on_account_switched
        )

        self.set_account(bduss, stoken)

    def set_account(self, bduss: str, stoken: str):
        """重新设置账户"""
        # 清理上个账号的通知信息
        self.latest_notify_text = ''
        self.latest_count = -1
        self.unread_msg_counts = {}
        if toasting.IS_AT_LEAST_WIN10:
            toasting.windows_global_toaster.remove_toast_group('tiebaInteractMsg')
            toasting.windows_global_toaster.remove_toast_group('tiebaPrivateMsg')

        self.bduss = bduss
        self.stoken = stoken
        account_manager = account_mgr.GlobalAccountContainer.get_current_manager()
        self.account_obj = account_manager.get_account_by_bduss(bduss)
        if self.is_running and self.account_obj:
            self.private_message_manager.start(self.account_obj)
        else:
            self.private_message_manager.stop(wait=False)
        if self.is_running:
            self.event_queue.put('query_msg')

    def _on_account_switched(self, account):
        self.set_account(account.bduss, account.stoken)

    def start_sync(self):
        """开始状态同步"""
        if self.sync_thread is None or not self.sync_thread.is_alive():
            self.event_queue = queue.Queue()
            self.sync_thread = start_background_thread(self.unread_notice_sync_thread)
        if self.account_obj:
            self.private_message_manager.start(self.account_obj)

    def stop_sync(self):
        """停止状态同步"""
        if self.is_running:
            self.event_queue.put('stop')
        self.private_message_manager.stop(wait=False)

    def run_msg_sync_immedently(self):
        """立刻执行一次消息同步"""
        if self.is_running:
            self.event_queue.put('query_msg')

    def have_basic_unread_notice(self):
        """当前是否存在未读的点赞、回复、@、私信通知"""
        return self.get_basic_unread_notice_count() != 0

    def have_unread_notice(self):
        """当前是否存在未读通知"""
        return self.get_unread_notice_count(UnreadMessageType.TOTAL_COUNT) != 0

    def get_basic_unread_notice_count(self):
        """获取未读的点赞、回复、@、私信通知数"""
        return (self.get_unread_notice_count(UnreadMessageType.AGREE) +
                self.get_unread_notice_count(UnreadMessageType.AT) +
                self.get_unread_notice_count(UnreadMessageType.REPLY)+
                self.get_unread_notice_count(UnreadMessageType.PRIVATE))

    def get_unread_notice_count(self, msg_type):
        """获取某个类型的未读通知数"""
        if msg_type != UnreadMessageType.PRIVATE:
            return self.unread_msg_counts.get(msg_type, 0)
        return self.private_message_manager.get_unread_count(self.account_obj)

    def send_private_message(self, peer_user_id, content):
        return self.private_message_manager.send_message(
            self.account_obj,
            peer_user_id,
            content,
        )

    def mark_private_session_read(self, peer_user_id):
        self.private_message_manager.mark_read(
            self.account_obj,
            peer_user_id,
        )

    def save_toast_settings(self, ntype):
        profile_mgr.local_config["notify_settings"][ntype] = False
        profile_mgr.save_local_config()

    def show_offline_toast(self):
        def open_network_panel():
            if platform.system() == 'Windows':  # windows 系统
                if int(platform.version().split('.')[-1]) < 10240:  # win10以下系统
                    subprocess.call('control /name Microsoft.NetworkandSharingCenter', shell=True)
                else:
                    # win10 以后系统调用 UWP 设置
                    open_url_in_browser('ms-settings:network')

        if profile_mgr.local_config["notify_settings"]["offline_notify"]:
            toasting.showMessage('你的电脑未连接到互联网',
                                 '本软件的主要功能将无法使用。\n单击此通知可打开系统的网络设置界面。',
                                 buttons=[toasting.Button('关闭此类通知',
                                                          lambda: self.save_toast_settings('offline_notify'))],
                                 callback=open_network_panel)

    def show_interact_toast(self, title, text, icon_path=''):
        async def set_read():
            async with aiotieba.Client(self.bduss, self.stoken, proxy=True) as client:
                # 把互动消息全部获取一遍，这样服务器就会标记已读
                await client.get_replys()
                await client.get_ats()

                payload = {
                    'BDUSS': self.bduss,
                    '_client_type': '2',
                    '_client_version': request_mgr.TIEBA_CLIENT_VERSION,
                    'rn': '20',
                    'stoken': self.stoken,
                }
                request_mgr.run_post_api('/c/u/feed/agreeme', payloads=request_mgr.calc_sign(payload),
                                         use_mobile_header=True, host_type=2)

                self.run_msg_sync_immedently()

        def start_async(func):
            new_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(new_loop)
            asyncio.run(func())

        toasting.showMessage(title,
                             text,
                             icon=icon_path,
                             buttons=[toasting.Button('标记为已读', lambda: start_async(set_read)),
                                      toasting.Button('关闭此类通知',
                                                      lambda: self.save_toast_settings('enable_interact_notify'))],
                             callback=self.activeWindow.emit,
                             group='tiebaInteractMsg')

    def on_private_messages(self, messages):
        """接收账号私信连接的新消息并发送桌面通知。"""
        if not profile_mgr.local_config["notify_settings"]["enable_interact_notify"]:
            return
        incoming = [
            message for message in messages
            if message.direction == 'in' and message.msg_type != 22 and message.notify
        ]
        if incoming:
            start_background_thread(self._show_private_message_toasts, (incoming,))

    def _show_private_message_toasts(self, messages):
        grouped = {}
        for message in messages:
            peer_id = int(message.session_key.split(':', 1)[-1])
            grouped.setdefault(peer_id, []).append(message)

        for peer_id, peer_messages in grouped.items():
            latest = max(peer_messages, key=lambda item: item.timestamp)
            title = latest.sender_name or f'用户 {peer_id}'
            text = cut_string(latest.text or '[新消息]', 80)
            icon_path = ''
            if latest.sender_portrait:
                link = (
                        'https://tb.himg.baidu.com/sys/portraith/item/'
                        + latest.sender_portrait.split('?', 1)[0]
                )
                try:
                    icon_path = download_toast_icon(link)
                except Exception as error:
                    logging.log_exception(error)

            toasting.showMessage(
                title,
                text,
                icon=icon_path,
                buttons=[
                    toasting.Button(
                        '查看会话',
                        lambda uid=peer_id: self.privateSessionActivated.emit(uid),
                    ),
                    toasting.Button(
                        '关闭此类通知',
                        lambda: self.save_toast_settings('enable_interact_notify'),
                    ),
                ],
                callback=lambda uid=peer_id: self.privateSessionActivated.emit(uid),
                group='tiebaPrivateMsg',
                lowerText='贴吧私信',
            )

    def get_interactMsgAlter(self):
        """通过接口 https://tiebac.baidu.com/c/s/interactMsgAlter 获取详细的互动消息信息，并发出通知"""
        interact_count = self.get_basic_unread_notice_count()
        if profile_mgr.local_config["notify_settings"]["enable_interact_notify"] and interact_count > 0:
            payloads = {
                "BDUSS": self.bduss,
                "_client_type": "2",
                "_client_version": request_mgr.TIEBA_CLIENT_VERSION,
                "need_get_all": "1",
                "stoken": self.stoken,
            }
            resp = request_mgr.run_post_api('/c/s/interactMsgAlter',
                                            request_mgr.calc_sign(payloads),
                                            use_mobile_header=True,
                                            host_type=2)

            if not resp['data'].get('title'):
                return

            title = resp['data']['title']
            text = resp['data']['desc']
            notify_key_text = f'{title}\n{text}'

            if notify_key_text != self.latest_notify_text:
                self.latest_notify_text = notify_key_text
            else:
                return

            if icon_list := resp['data'].get("icon_list"):
                link = icon_list[-1]
                cache_path = download_toast_icon(link)
                self.show_interact_toast(title, text, cache_path)

    def run_sleeper(self):
        sleeper_time = 40

        for i in range(sleeper_time):
            time.sleep(1)
            if not self.event_queue.empty():
                return self.event_queue.get()

        return ''

    def unread_notice_sync_thread(self):
        """未读通知数同步线程"""
        self.is_running = True
        is_offline = False
        logging.log_INFO('notice syncer started')
        while True:
            try:
                if self.bduss and self.stoken:
                    self.load_unread_notice_from_api()
                    is_offline = False

                    if self.latest_count != self.get_basic_unread_notice_count():
                        self.latest_count = self.get_basic_unread_notice_count()
                        self.noticeCountChanged.emit()
                        if self.latest_count != 0:
                            start_background_thread(self.get_interactMsgAlter)
            except Exception as e:
                logging.log_exception(e)
                if not system_has_network() and not is_offline:
                    is_offline = True
                    self.show_offline_toast()
            finally:
                e = self.run_sleeper()
                if e == 'stop':
                    break
                elif e == 'query_msg':
                    continue
        self.is_running = False
        logging.log_INFO('notice syncer stopped')

    def load_unread_notice_from_api(self):
        """从接口重新加载未读通知数"""
        payloads = {
            "BDUSS": self.bduss,
            "_client_type": "2",
            "_client_version": request_mgr.TIEBA_CLIENT_VERSION,
            "stoken": self.stoken,
        }
        resp = request_mgr.run_post_api('/c/s/msg',
                                        request_mgr.calc_sign(payloads),
                                        use_mobile_header=True,
                                        host_type=2)
        self.unread_msg_counts = resp['message']
        if self.unread_msg_counts:
            self.unread_msg_counts['count'] = 0
            for k, v in tuple(self.unread_msg_counts.items()):
                if k != 'count':
                    self.unread_msg_counts['count'] += v
