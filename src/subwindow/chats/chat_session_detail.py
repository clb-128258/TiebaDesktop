"""统一私信、吧群和互动消息会话详情。"""
import math

from PyQt5.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QIcon, QTextDocument
from PyQt5.QtWidgets import (
    QAction,
    QHBoxLayout,
    QLabel,
    QLayout,
    QListWidgetItem,
    QSizePolicy,
    QWidget,
)

from publics import account_mgr, profile_mgr, qt_image, qt_window_mgr
from publics.base_ui_elements import base_ui, top_toast_widget, loading_widget
from publics.base_ui_elements.message_box import MessageBox
from publics.funcs import (
    cleanup_listWidget,
    get_exception_string,
    show_label_pixmap_with_animation,
    start_background_thread,
)

from ui import chat_session_detail

from publics.baidu_features.chats.chatroom_session import ChatRoomSessionWorker
from publics.baidu_features.chats.interaction import InteractionSessionProvider
from publics.baidu_features.chats.structs.models import ChatSessionType
from publics.baidu_features.chats.storage import ChatStore

from subwindow.chats.message_widget import ChatMessageWidget


class ChatSessionDetail(base_ui.InsideWidgetBaseQWidget, chat_session_detail.Ui_Form, base_ui.BackgroundImageManager):
    """
    聊天会话详情页
    可承载全部会话类型
    """

    toastRequested = pyqtSignal(object)
    detachRequested = pyqtSignal(bool)
    unsubscribeRequested = pyqtSignal(int)
    sessionChanged = pyqtSignal(object)
    _interactionLoaded = pyqtSignal(object)
    _interactionFailed = pyqtSignal(str)
    _chatroomDetailLoaded = pyqtSignal(object, object)
    _chatroomMessagesLoaded = pyqtSignal(object, object)
    _chatroomOlderFinished = pyqtSignal(int, object)
    _sendFinished = pyqtSignal(object, object, int)

    def __init__(
            self,
            bduss='',
            stoken='',
            parent=None,
            independent=False,
            account=None,
            private_message_syncer=None,
    ):
        super().__init__()
        self.setupUi(self)
        if parent is not None:
            self.setParent(parent)

        self.bduss = bduss
        self.stoken = stoken
        self.account = account or account_mgr.GlobalAccountContainer.get_current_account()
        self.private_message_syncer = private_message_syncer
        self.independent = independent
        self.current_session = None
        self._store = None
        self._chatroom_worker = None
        self._chatroom_messages = []
        self._chatroom_loading_older = False
        self._chatroom_has_more = True
        self._chatroom_scroll_ready = False
        self._private_messages = []
        self._private_cursor = None
        self._private_has_more = False
        self._private_loading_older = False
        self._private_scroll_ready = False
        self._interaction_entries = []
        self._interaction_category = ''
        self._interaction_page = 0
        self._interaction_has_more = True
        self._interaction_loading = False
        self._interaction_agree_cursor = 0
        self._interaction_scroll_ready = False
        self._load_version = 0
        self._cleaned = False

        self.setWindowIcon(QIcon('ui/tieba_logo_small.png'))
        self.init_ui_elements()
        self.reset_theme()

        if independent:
            self.setWindowFlags(Qt.WindowCloseButtonHint | Qt.WindowMinMaxButtonsHint)
            self.toolButton_2.hide()
            self.top_toaster = top_toast_widget.TopToaster()
            self.top_toaster.setCoverWidget(self)
            self.toastRequested.connect(self.top_toaster.showToast)

        self.listWidget.setStyleSheet(
            'QListWidget{outline:0px;background-color:transparent;}'
            'QListWidget::item{background-color:transparent;}'
        )
        self.listWidget.verticalScrollBar().setSingleStep(30)
        self.listWidget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.listWidget.verticalScrollBar().valueChanged.connect(self._load_visible_images)
        self.listWidget.verticalScrollBar().valueChanged.connect(self._on_message_scroll)

        self._resize_layout_timer = QTimer(self)
        self._resize_layout_timer.setSingleShot(True)
        self._resize_layout_timer.setInterval(50)
        self._resize_layout_timer.timeout.connect(self._load_visible_images)

        self.portrait_image = qt_image.MultipleImage()
        self.portrait_image.currentPixmapChanged.connect(
            lambda pixmap: show_label_pixmap_with_animation(self.label, pixmap)
        )
        self.portrait_image.currentPixmapChanged.connect(
            lambda pixmap: self.setWindowIcon(QIcon(pixmap))
        )
        self.destroyed.connect(self.portrait_image.destroyImage)
        self.destroyed.connect(self._cleanup)

        self.pushButton_3.clicked.connect(self.send_current_message)
        self.textEdit.textChanged.connect(self._update_send_button)
        self.toolButton.clicked.connect(self.show_more_menu)
        self.toolButton_2.clicked.connect(self.open_independent_window)

        self._interactionLoaded.connect(self._render_interaction_messages)
        self._interactionFailed.connect(self._show_error)
        self._chatroomMessagesLoaded.connect(self._render_chatroom_messages)
        self._chatroomDetailLoaded.connect(self._render_chatroom_detail)
        self._chatroomOlderFinished.connect(
            self._on_chatroom_older_finished
        )
        self._sendFinished.connect(self._on_send_finished)

        if self.account:
            self.set_account(
                self.bduss,
                self.stoken,
                self.account.uid,
            )

    def closeEvent(self, event):
        self._cleanup()
        event.accept()
        if self.independent:
            qt_window_mgr.del_window(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)

        self._resize_layout_timer.start()
        if self.independent:
            self.scale_bg_image()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.independent:
            self.draw_bg_on_painter(event)

    def reset_theme(self):
        super().reset_theme()

        if self.independent:
            base_ui.set_widget_background_mode(self)
            self.scale_bg_image()

        self.loading_widget.reset_theme()

        self.add_extend_qss('QToolButton{icon-size: 25px; border-radius: 9px;}')

        font_color = profile_mgr.get_theme_policy_string()[1]
        self.toolButton_2.setIcon(QIcon(f'ui/icon_{font_color}/jumpto.png'))
        self.toolButton.setIcon(QIcon(f'ui/icon_{font_color}/more_horiz.png'))

        self.label_2.setStyleSheet(
            f'QLabel{{color:{profile_mgr.get_theme_font_color_string()};}}'
        )
        self.label_3.setStyleSheet('QLabel{color:grey;}')
        for row in range(self.listWidget.count()):
            widget = self.listWidget.itemWidget(self.listWidget.item(row))
            if widget is not None and hasattr(widget, 'reset_theme'):
                widget.reset_theme()

    def init_ui_elements(self):
        self.loading_widget = loading_widget.LoadingFlashWidget(caption='消息正在赶来的路上...')
        self.loading_widget.cover_widget(self)
        self.loading_widget.hide()

    def set_account(self, bduss, stoken, uid):
        self.close_session()

        self._load_version += 1
        self.current_session = None

        current_account = account_mgr.GlobalAccountContainer.get_current_account()
        if current_account and current_account.uid == int(uid or 0):
            self.account = current_account
        self.bduss = bduss
        self.stoken = stoken

        # 清理消息存储
        if self._store is not None:
            self._store.close()
        self._store = ChatStore(uid)

    def set_session(self, session, force=False):
        if session is None:
            self.clear_view()
            return
        if (
                not force
                and self.current_session is not None
                and self.current_session.key == session.key
        ):
            return

        self.close_session()

        self.current_session = session

        self._load_version += 1
        load_version = self._load_version

        self.clear_view()

        self.label_2.setText(session.title or '会话')
        self.setWindowTitle(session.title or '聊天会话')
        self.label_3.setText(self._detail_text(session))
        self._set_header_avatar(session)
        self.frame.setVisible(session.session_type in (
            ChatSessionType.PRIVATE,
            ChatSessionType.CHATROOM,
        ))

        if session.session_type == ChatSessionType.PRIVATE:
            self._load_private_messages(session)
        elif session.session_type == ChatSessionType.CHATROOM:
            self._start_chatroom_worker(session, load_version)
        elif session.session_type == ChatSessionType.INTERACTION:
            self._interaction_category = session.extra.get('category', '')
            self._interaction_page = 0
            self._interaction_has_more = True
            self._interaction_loading = False
            self._interaction_agree_cursor = 0
            self._interaction_scroll_ready = False
            self._start_interaction_load(load_version, load_more=False)

        self._update_send_button()

    def clear_view(self):
        self._clear_message_widgets()
        self.label_2.clear()
        self.label_3.clear()
        self.textEdit.clear()

    def clear_session(self, wait=True):
        self._load_version += 1
        self.close_session(wait=wait)
        self.current_session = None
        self.clear_view()

    def shutdown_nonblocking(self):
        self.close_session(wait=False)

    def close_session(self, wait=True):
        if self._chatroom_worker is not None:
            if wait:
                self._chatroom_worker.stop(wait=True)
                self._chatroom_worker = None
            else:
                self._chatroom_worker.request_stop()
        self._chatroom_messages = []
        self._chatroom_loading_older = False
        self._chatroom_has_more = True
        self._chatroom_scroll_ready = False
        self._private_messages = []
        self._private_cursor = None
        self._private_has_more = False
        self._private_loading_older = False
        self._private_scroll_ready = False
        self._interaction_entries = []
        self._interaction_loading = False
        self._interaction_scroll_ready = False

    def suspend_chatroom(self, wait=True):
        if self.current_session is not None and self.current_session.is_chatroom:
            self.close_session(wait=wait)

    def resume_chatroom(self):
        if (
                self.current_session is not None
                and self.current_session.is_chatroom
                and self._chatroom_worker is None
        ):
            self.set_session(self.current_session, force=True)

    def _cleanup(self):
        if self._cleaned:
            return
        self._cleaned = True
        self.clear_session(wait=False)
        self.portrait_image.destroyImage()
        if self._store is not None:
            self._store.close()
            self._store = None

    def _detail_text(self, session):
        if session.session_type == ChatSessionType.PRIVATE:
            return '私信聊天'
        if session.session_type == ChatSessionType.CHATROOM:
            forum_name = session.extra.get('forum_name', '')
            return f'{forum_name}吧' if forum_name else ''
        if session.session_type == ChatSessionType.INTERACTION:
            return {
                'reply': '查看回复我的评论',
                'at': '查看@我的人',
                'agree': '查看点赞我的人',
            }.get(session.extra.get('category'), '互动消息')

    def _load_private_messages(self, session):
        self._ensure_store()
        messages, self._private_has_more, self._private_cursor = (
            self._store.get_messages_page(session.target_id)
        )
        self._private_messages = messages
        if not messages:
            self._add_placeholder('暂无聊天记录')
        else:
            self._render_chat_messages(messages, show_sender=False)
            QTimer.singleShot(200, self._enable_private_scroll)
        if self.private_message_syncer is not None:
            self.private_message_syncer.mark_private_session_read(session.target_id)
        self.sessionChanged.emit(session)

    def _ensure_store(self):
        if self._store is None:
            uid = self.account.uid if self.account is not None else 0
            self._store = ChatStore(uid)

    def _start_interaction_load(self, load_version, load_more):
        if not self.bduss or not self.stoken:
            self._add_placeholder('登录后即可查看互动消息')
            return
        if self._interaction_loading or (load_more and not self._interaction_has_more):
            return

        if not load_more:
            self.loading_widget.show()

        self._interaction_loading = True
        self._interaction_scroll_ready = False
        bduss = self.bduss
        stoken = self.stoken
        category = self._interaction_category
        page = self._interaction_page + 1
        agree_cursor = self._interaction_agree_cursor

        def load():
            provider = InteractionSessionProvider(bduss, stoken)
            try:
                entries, has_more, next_cursor = provider.load_page(
                    category,
                    page,
                    agree_cursor,
                )
            except Exception as error:
                if load_version == self._load_version:
                    self._safe_emit('_interactionFailed', get_exception_string(error))
                    self._safe_emit(
                        '_interactionLoaded',
                        (load_version, category, [], False, page, load_more, agree_cursor),
                    )
            else:
                self._safe_emit(
                    '_interactionLoaded',
                    (load_version, category, entries, has_more, page, load_more, next_cursor),
                )

        start_background_thread(load)

    def _safe_emit(self, signal_name, *args):
        try:
            signal = getattr(self, signal_name)
            signal.emit(*args)
        except (RuntimeError, AttributeError):
            pass

    def _render_interaction_messages(self, result):
        (
            load_version,
            category,
            entries,
            has_more,
            page,
            load_more,
            agree_cursor,
        ) = result

        if load_version != self._load_version:
            return
        if category != self._interaction_category:
            return

        self._interaction_loading = False
        self._interaction_page = page
        self._interaction_has_more = has_more
        self._interaction_agree_cursor = agree_cursor
        if not load_more:
            self._interaction_entries = []
            cleanup_listWidget(self.listWidget)

        existing_keys = {
            (
                item.category,
                item.data.get('thread_id', 0),
                item.data.get('post_id', 0),
                item.timestamp,
            )
            for item in self._interaction_entries
        }
        new_entries = []
        for entry in entries:
            key = (
                entry.category,
                entry.data.get('thread_id', 0),
                entry.data.get('post_id', 0),
                entry.timestamp,
            )
            if key not in existing_keys:
                existing_keys.add(key)
                new_entries.append(entry)
        self._interaction_entries.extend(new_entries)

        self.loading_widget.hide()

        if page == 1 and not new_entries:
            self._interaction_has_more = False
            self._add_placeholder('暂无互动消息')
            return
        if load_more and not new_entries:
            self._interaction_has_more = False
            self._interaction_scroll_ready = True
            return
        self.listWidget.setUpdatesEnabled(False)
        try:
            for entry in new_entries:
                self._append_interaction_entry(entry)
        finally:
            self.listWidget.setUpdatesEnabled(True)
            self._refresh_message_list_layout()
        if page == 1:
            self.listWidget.scrollToTop()

        QTimer.singleShot(180, self._enable_interaction_scroll)
        QTimer.singleShot(0, self._load_visible_images)

    def _enable_interaction_scroll(self):
        if (
                self.current_session is not None
                and self.current_session.is_interaction
        ):
            self._interaction_scroll_ready = True

    def _on_message_scroll(self, value):
        scrollbar = self.listWidget.verticalScrollBar()

        if (self.current_session is not None
                and self.current_session.is_chatroom):
            scrollbar = self.listWidget.verticalScrollBar()
            if (
                    self._chatroom_scroll_ready
                    and not self._chatroom_loading_older
                    and self._chatroom_has_more
                    and scrollbar.maximum() > scrollbar.minimum()
                    and value <= scrollbar.minimum() + 2
            ):
                self._load_older_chatroom_messages()
            return

        if (
                self.current_session is not None
                and self.current_session.is_private
        ):
            if (
                    self._private_scroll_ready
                    and not self._private_loading_older
                    and self._private_has_more
                    and scrollbar.maximum() > scrollbar.minimum()
                    and value <= scrollbar.minimum() + 2
            ):
                self._load_older_private_messages()
            return

        if (
                not self._interaction_scroll_ready
                or self._interaction_loading
                or not self._interaction_has_more
                or self.current_session is None
                or not self.current_session.is_interaction
        ):
            return

        if 0 < scrollbar.maximum() <= value:
            self._start_interaction_load(self._load_version, load_more=True)

    def _enable_private_scroll(self):
        if self.current_session is not None and self.current_session.is_private:
            self._private_scroll_ready = True

    def _load_older_private_messages(self):
        if (
                self.current_session is None
                or not self.current_session.is_private
                or self._private_loading_older
                or not self._private_has_more
                or self._private_cursor is None
        ):
            return

        session_id = self.current_session.target_id
        messages, has_more, cursor = self._store.get_messages_page(
            session_id,
            before=self._private_cursor,
        )
        self._private_has_more = has_more
        self._private_cursor = cursor
        if not messages:
            self._private_has_more = False
            return

        self._private_loading_older = True
        scrollbar = self.listWidget.verticalScrollBar()
        old_value = scrollbar.value()
        old_height = self.listWidget.verticalScrollBar().maximum()
        self.listWidget.setUpdatesEnabled(False)
        try:
            for row, message in enumerate(messages):
                item, widget = self._create_chat_message_item(
                    message,
                    show_sender=False,
                )
                self.listWidget.insertItem(row, item)
                self.listWidget.setItemWidget(item, widget)
                self._adjust_message_item_height(item)
        finally:
            self.listWidget.setUpdatesEnabled(True)
            self._refresh_message_list_layout()
        self._private_messages = messages + self._private_messages
        QTimer.singleShot(
            0,
            lambda: self._restore_private_scroll(old_value, old_height),
        )
        QTimer.singleShot(180, self._finish_private_page_load)
        QTimer.singleShot(0, self._load_visible_images)

    def _restore_private_scroll(self, old_value, old_height):
        if self.current_session is None or not self.current_session.is_private:
            return
        scrollbar = self.listWidget.verticalScrollBar()
        added_height = max(0, scrollbar.maximum() - old_height)
        scrollbar.setValue(min(old_value + added_height, scrollbar.maximum()))

    def _finish_private_page_load(self):
        self._private_loading_older = False

    def _load_older_chatroom_messages(self):
        if (
                self._chatroom_worker is None
                or self._chatroom_loading_older
                or not self._chatroom_messages
        ):
            return

        anchors = [
            int(message.message_id)
            for message in self._chatroom_messages
            if int(message.message_id or 0) > 0
        ]
        if not anchors:
            self._chatroom_has_more = False
            return

        self._chatroom_loading_older = True
        load_version = self._load_version
        future = self._chatroom_worker.load_older_messages(
            min(anchors),
            30,
        )

        def finished(done):
            try:
                result = done.result()
            except Exception as error:
                result = {'error': error}
            self._safe_emit(
                '_chatroomOlderFinished',
                load_version,
                result,
            )

        future.add_done_callback(finished)

    def _on_chatroom_older_finished(self, load_version, result):
        if load_version != self._load_version:
            return
        self._chatroom_loading_older = False
        if not isinstance(result, dict):
            return
        error = result.get('error')
        if error is not None:
            self._show_error(get_exception_string(error))
            return
        self._chatroom_has_more = bool(result.get('has_more'))

    def _append_interaction_entry(self, entry):
        from subwindow.thread_agreed_item import AgreedThreadItem
        from subwindow.thread_reply_item import ReplyItem

        data = entry.data
        if entry.category == 'agree':
            item_widget = AgreedThreadItem(self.bduss, self.stoken)
            item_widget.item_type = data['item_type']
            item_widget.portrait = data['portrait']
            item_widget.thread_id = data['thread_id']
            item_widget.post_id = data['post_id']
            item_widget.setdatas(
                data['portrait'],
                data['user_name'],
                data['content'],
                data['pic_link'],
                data['post_time_str'],
                '在 <a href="tieba_forum://{fid}">{fname}吧</a> '
                '的主题贴 <a href="tieba_thread://{tid}">{tname}</a> '
                '内为你发布的以下内容点了赞：'.format(
                    fname=data['forum_name'],
                    tname=data['thread_title'],
                    tid=data['thread_id'],
                    fid=data['forum_id'],
                ),
            )
        else:
            item_widget = ReplyItem(self.bduss, self.stoken)
            item_widget.messageAdded.connect(self.toastRequested.emit)
            item_widget.show_msg_outside = True
            item_widget.load_by_callback = True
            item_widget.is_comment = data['is_subfloor']
            item_widget.portrait = data['portrait']
            item_widget.thread_id = data['thread_id']
            item_widget.post_id = data['post_id']
            item_widget.forum_id = data['forum_id']
            item_widget.subcomment_show_thread_button = True
            item_widget.set_reply_text(
                '{sub_floor}在 <a href="tieba_forum://{fid}">{fname}吧</a> '
                '的主题贴 <a href="tieba_thread://{tid}">{tname}</a> '
                '中{ptype}了你：'.format(
                    fname=data['forum_name'],
                    tname=data['thread_title'],
                    tid=data['thread_id'],
                    fid=data['forum_id'],
                    sub_floor='[楼中楼] ' if data['is_subfloor'] else '[回复贴] ',
                    ptype='回复' if data['type'] == 'reply' else '@',
                )
            )
            item_widget.setdatas(
                data['portrait'],
                data['user_name'],
                False,
                data['content'],
                [],
                -1,
                data['post_time_str'],
                '',
                -2,
                -1,
                -1,
                False,
            )

        self._enable_wrapped_layout(item_widget)
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        item_widget.setMaximumWidth(760)
        layout.addStretch(1)
        layout.addWidget(item_widget, 8)
        layout.addStretch(1)

        item = QListWidgetItem()
        item.setData(Qt.UserRole + 1, item_widget)
        self.listWidget.addItem(item)
        self.listWidget.setItemWidget(item, container)
        self._adjust_message_item_height(item)
        QTimer.singleShot(
            0,
            lambda current_item=item: self._force_adjust_interaction_item(current_item),
        )
        for image_name in ('left_image', 'portrait_image'):
            image_loader = getattr(item_widget, image_name, None)
            if image_loader is not None:
                image_loader.currentPixmapChanged.connect(
                    lambda _pixmap, current_item=item: QTimer.singleShot(
                        0,
                        lambda: self._force_adjust_interaction_item(current_item),
                    )
                )

    def _force_adjust_interaction_item(self, item):
        if not self._is_live_list_item(item):
            return
        inner_widget = item.data(Qt.UserRole + 1)
        if isinstance(inner_widget, QWidget):
            inner_widget._layout_width = None
            layout = inner_widget.layout()
            if layout is not None:
                layout.invalidate()
            inner_widget.adjustSize()
        self._adjust_message_item_height(item)

    def _enable_wrapped_layout(self, widget):
        for name in ('label_6', 'label_10'):
            label = getattr(widget, name, None)
            if label is None:
                continue
            label.setWordWrap(True)
            label.setMaximumHeight(16777215)
            label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
            policy = label.sizePolicy()
            policy.setHeightForWidth(True)
            policy.setHorizontalPolicy(QSizePolicy.Expanding)
            policy.setVerticalPolicy(QSizePolicy.Fixed)
            label.setSizePolicy(policy)

        image_label = getattr(widget, 'label_2', None)
        horizontal_layout = getattr(widget, 'horizontalLayout', None)
        if image_label is not None and horizontal_layout is not None:
            horizontal_layout.setAlignment(
                image_label,
                Qt.AlignLeft | Qt.AlignTop,
            )

    def _start_chatroom_worker(self, session, load_version):
        self.loading_widget.show()
        worker = ChatRoomSessionWorker(
            self.account,
            session.target_id,
            session.extra.get('fid', 0),
            on_messages=lambda messages: self._safe_emit(
                '_chatroomMessagesLoaded',
                load_version,
                messages,
            ),
            on_error=lambda error: self._safe_emit(
                '_interactionFailed',
                get_exception_string(error),
            ),
            on_detail=lambda detail: self._safe_emit(
                '_chatroomDetailLoaded',
                load_version,
                detail,
            ),
        )
        self._chatroom_worker = worker
        worker.start()

    def _render_chatroom_detail(self, load_version, detail):
        if (
                load_version != self._load_version
                or self.current_session is None
                or not self.current_session.is_chatroom
        ):
            return
        self.current_session.title = detail.name or self.current_session.title
        self.current_session.avatar = detail.avatar or self.current_session.avatar
        self.current_session.extra['fid'] = detail.fid or self.current_session.extra.get('fid', 0)
        self.current_session.extra['forum_name'] = detail.fname
        self.current_session.extra['member_num'] = detail.member_num
        self.label_2.setText(self.current_session.title)
        self.label_3.setText(
            f'{detail.fname}吧 | 热度 {detail.member_num}'
            if detail.fname
            else f'热度 {detail.member_num}'
        )
        self._set_header_avatar(self.current_session)
        self.setWindowTitle(self.current_session.title)
        self.sessionChanged.emit(self.current_session)

        self.loading_widget.hide()

    def _render_chatroom_messages(self, load_version, messages):
        if load_version != self._load_version:
            return

        messages = list(messages or [])
        signature = [
            self._message_signature(message)
            for message in messages
        ]
        old_signature = [
            self._message_signature(message)
            for message in self._chatroom_messages
        ]
        if signature == old_signature:
            return

        old_messages = list(self._chatroom_messages)
        was_empty = not old_messages or self.listWidget.count() == 0
        scrollbar = self.listWidget.verticalScrollBar()
        old_value = scrollbar.value()
        at_bottom = (
                scrollbar.maximum() - old_value <= 4
                or scrollbar.maximum() <= scrollbar.minimum()
        )
        self._chatroom_messages = messages
        self.loading_widget.hide()

        if not messages:
            cleanup_listWidget(self.listWidget)
            self._add_placeholder('本群暂无消息')
            self._chatroom_has_more = False
            return

        if was_empty:
            cleanup_listWidget(self.listWidget)

            for message in messages:
                item, widget = self._create_chat_message_item(
                    message,
                    show_sender=True,
                )
                self.listWidget.addItem(item)
                self.listWidget.setItemWidget(item, widget)
                self._adjust_message_item_height(item)

            self._chatroom_has_more = True
            self._chatroom_scroll_ready = False
            self._refresh_message_list_layout()
            self.listWidget.scrollToBottom()

            QTimer.singleShot(200, self._enable_chatroom_scroll)
        else:
            prepend_height = self._sync_chatroom_message_items(
                messages,
                old_messages,
            )
            if at_bottom:
                self.listWidget.scrollToBottom()
            elif prepend_height:
                target = old_value + prepend_height
                QTimer.singleShot(
                    0,
                    lambda: self._restore_chatroom_scroll(target),
                )

        self._refresh_message_list_layout()
        QTimer.singleShot(10, self._load_visible_images)
        if self.current_session is not None and messages:
            last = messages[-1]
            self.current_session.subtitle = last.text
            self.current_session.timestamp = last.timestamp
            self.sessionChanged.emit(self.current_session)

    def _enable_chatroom_scroll(self):
        if (
                self.current_session is not None
                and self.current_session.is_chatroom
        ):
            self._chatroom_scroll_ready = True

    def _restore_chatroom_scroll(self, target):
        if (
                self.current_session is None
                or not self.current_session.is_chatroom
        ):
            return
        scrollbar = self.listWidget.verticalScrollBar()
        scrollbar.setValue(min(max(0, target), scrollbar.maximum()))

    def _sync_chatroom_message_items(self, messages, old_messages):
        desired_keys = [
            self._message_key(message)
            for message in messages
        ]
        desired_key_set = set(desired_keys)
        old_by_key = {
            self._message_key(message): message
            for message in old_messages
        }
        first_old_key = (
            self._message_key(old_messages[0])
            if old_messages
            else None
        )
        if first_old_key in desired_key_set:
            first_old_row = desired_keys.index(first_old_key)
            prepend_keys = set(desired_keys[:first_old_row])
        else:
            prepend_keys = set()

        item_by_key = {}
        for row in range(self.listWidget.count()):
            item = self.listWidget.item(row)
            key = item.data(Qt.UserRole)
            if key:
                item_by_key[key] = item

        for row in range(self.listWidget.count() - 1, -1, -1):
            item = self.listWidget.item(row)
            key = item.data(Qt.UserRole)
            if key in desired_key_set:
                continue
            item_by_key.pop(key, None)
            widget = self.listWidget.itemWidget(item)
            if widget is not None:
                self.listWidget.removeItemWidget(item)
                widget.hide()
                widget.deleteLater()
            stale_item = self.listWidget.takeItem(row)
            stale_item.setData(Qt.UserRole, None)
            del stale_item

        prepend_height = 0
        self.listWidget.setUpdatesEnabled(False)
        try:
            for row, message in enumerate(messages):
                key = desired_keys[row]
                item = item_by_key.get(key)
                if item is None:
                    item, widget = self._create_chat_message_item(
                        message,
                        show_sender=True,
                    )
                    self.listWidget.insertItem(row, item)
                    self.listWidget.setItemWidget(item, widget)
                    self._adjust_message_item_height(item)
                    if key in prepend_keys:
                        prepend_height += item.sizeHint().height()
                else:
                    old_message = old_by_key.get(key)
                    if (
                            old_message is None
                            or self._message_signature(old_message)
                            != self._message_signature(message)
                    ):
                        self._replace_chat_message_widget(item, message)
                    current_row = self.listWidget.row(item)
                    if current_row != row:
                        widget = self.listWidget.itemWidget(item)
                        self.listWidget.removeItemWidget(item)
                        moved_item = self.listWidget.takeItem(current_row)
                        self.listWidget.insertItem(row, moved_item)
                        if widget is not None:
                            self.listWidget.setItemWidget(
                                moved_item,
                                widget,
                            )
                        item = moved_item
                item_by_key[key] = item
        finally:
            self.listWidget.setUpdatesEnabled(True)
        return prepend_height

    def _replace_chat_message_widget(self, item, message):
        old_widget = self.listWidget.itemWidget(item)
        if old_widget is not None:
            self.listWidget.removeItemWidget(item)
            old_widget.hide()
            old_widget.deleteLater()
        item.setData(Qt.UserRole, self._message_key(message))
        widget = ChatMessageWidget(message, show_sender=True)
        self.listWidget.setItemWidget(item, widget)
        widget.contentSizeChanged.connect(
            lambda current_item=item: self._adjust_message_item_height(
                current_item
            )
        )
        self._adjust_message_item_height(item)

    def _create_chat_message_item(self, message, show_sender):
        widget = ChatMessageWidget(message, show_sender=show_sender)
        item = QListWidgetItem()
        item.setData(Qt.UserRole, self._message_key(message))
        widget.contentSizeChanged.connect(
            lambda current_item=item: self._adjust_message_item_height(
                current_item
            )
        )

        return item, widget

    @staticmethod
    def _message_key(message):
        message_id = int(message.message_id or 0)
        if message_id:
            return f'id:{message_id}'
        return (
            f'fallback:{message.timestamp}:{message.sender_id}:'
            f'{message.msg_type}:{message.text}'
        )

    @staticmethod
    def _message_signature(message):
        reply = message.reply_content or {}
        thread_share = message.thread_share or {}
        at_users = tuple(
            (
                user.get('user_id', 0),
                user.get('user_name', ''),
                user.get('portrait', ''),
            )
            for user in (message.at_users or [])
        )
        return (
            message.message_id,
            message.timestamp,
            message.sender_id,
            message.sender_name,
            message.msg_type,
            message.text,
            tuple(message.image_urls or []),
            tuple(message.image_thumbnail_urls or []),
            message.image_width,
            message.image_height,
            bool(message.is_system),
            (
                reply.get('user_id', 0),
                reply.get('user_name', ''),
                reply.get('text', ''),
            ),
            at_users,
            (
                thread_share.get('thread_id', 0),
                thread_share.get('title', ''),
                thread_share.get('forum_id', 0),
                thread_share.get('forum_name', ''),
                thread_share.get('forum_avatar', ''),
                thread_share.get('author_portrait', ''),
                thread_share.get('author_name', ''),
                thread_share.get('abstract', ''),
                tuple(thread_share.get('image_urls', [])),
                thread_share.get('video_url', ''),
                thread_share.get('video_duration', 0),
                thread_share.get('video_play_count', 0),
            ),
        )

    def _render_chat_messages(self, messages, show_sender):
        self._clear_message_widgets()
        self.listWidget.setUpdatesEnabled(False)

        for message in messages:
            item, widget = self._create_chat_message_item(
                message,
                show_sender,
            )
            self.listWidget.addItem(item)
            self.listWidget.setItemWidget(item, widget)
            self._adjust_message_item_height(item)

        self.listWidget.setUpdatesEnabled(True)
        self._refresh_message_list_layout()
        self.listWidget.scrollToBottom()

        QTimer.singleShot(10, self._load_visible_images)

    def _clear_message_widgets(self):
        scrollbar = self.listWidget.verticalScrollBar()
        previous_blocked = scrollbar.blockSignals(True)
        try:
            while self.listWidget.count():
                item = self.listWidget.item(0)
                widget = self.listWidget.itemWidget(item)
                if widget is not None:
                    self.listWidget.removeItemWidget(item)
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
                removed_item = self.listWidget.takeItem(0)
                del removed_item
        finally:
            scrollbar.blockSignals(previous_blocked)

    def _refresh_message_list_layout(self):
        self.listWidget.doItemsLayout()
        self.listWidget.updateGeometries()
        self.listWidget.viewport().update()

    def _adjust_message_item_height(self, item):
        if not self._is_live_list_item(item):
            return
        width = max(80, self.listWidget.viewport().width())
        list_item_widget = self.listWidget.itemWidget(item)
        if list_item_widget is None:
            return
        inner_widget = list_item_widget
        if not isinstance(list_item_widget, ChatMessageWidget):
            stored_widget = item.data(Qt.UserRole + 1)
            if isinstance(stored_widget, QWidget):
                inner_widget = stored_widget
        if list_item_widget is not inner_widget:
            list_item_widget.setFixedWidth(width)
        if isinstance(inner_widget, ChatMessageWidget):
            inner_widget.setFixedWidth(width)
            height = inner_widget.preferred_height(width)
        elif isinstance(inner_widget, QWidget):
            inner_width = max(140, min(760, width - 24))
            if (
                    getattr(inner_widget, '_layout_width', None) == inner_width
                    and hasattr(inner_widget, '_layout_height')
            ):
                inner_widget.setFixedHeight(inner_widget._layout_height)
                item.setSizeHint(QSize(
                    width,
                    inner_widget._layout_height + 4,
                ))
                return
            inner_widget.setFixedWidth(inner_width)
            inner_widget.setMinimumHeight(0)
            inner_widget.setMaximumHeight(16777215)
            self._resize_interaction_labels(inner_widget, inner_width)
            self._activate_interaction_layouts(inner_widget)
            inner_widget.adjustSize()
            height = inner_widget.sizeHint().height()
            layout = inner_widget.layout()
            if layout is not None:
                height_for_width = layout.heightForWidth(inner_width)
                if height_for_width > 0:
                    height = max(height, height_for_width)
            height = max(50, height)
            inner_widget._layout_width = inner_width
            inner_widget._layout_height = height
            inner_widget.setFixedHeight(height)
        else:
            height = max(50, item.sizeHint().height())
        item.setSizeHint(QSize(width, max(50, height + 4)))

    def _is_live_list_item(self, item):
        if item is None:
            return False
        try:
            return self.listWidget.row(item) >= 0
        except RuntimeError:
            return False

    def _resize_interaction_labels(self, widget, width):
        label_6 = getattr(widget, 'label_6', None)
        label_10 = getattr(widget, 'label_10', None)
        image_width = 0
        image_label = getattr(widget, 'label_2', None)
        if image_label is not None and not image_label.isHidden():
            image_width = max(image_label.width(), 100)

        if label_6 is not None and not label_6.isHidden():
            self._set_interaction_label_height(
                label_6,
                width - image_width - 18,
            )
        if label_10 is not None and not label_10.isHidden():
            self._set_interaction_label_height(
                label_10,
                width - 18,
                minimum=26,
            )

    @staticmethod
    def _activate_interaction_layouts(widget):
        layouts = widget.findChildren(QLayout)
        for layout in layouts:
            layout.invalidate()
        for layout in reversed(layouts):
            layout.activate()

    def _set_interaction_label_height(self, label, width, minimum=18):
        width = max(40, width)
        label.setMinimumHeight(0)
        label.setMaximumHeight(16777215)
        document_height = self._document_height(label, width)
        layout_height = label.heightForWidth(width)
        height = max(minimum, document_height, layout_height)
        label.setFixedHeight(height)

    @staticmethod
    def _document_height(label, width):
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(label.font())
        text = label.text()
        if Qt.mightBeRichText(text):
            document.setHtml(text)
        else:
            document.setPlainText(text)
        document.setTextWidth(max(40, width))
        return max(18, int(math.ceil(document.size().height())) + 6)

    def _add_placeholder(self, text):
        label = QLabel(text)
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet('QLabel{color:grey;padding:30px;}')
        item = QListWidgetItem()
        item.setSizeHint(label.sizeHint())
        self.listWidget.addItem(item)
        self.listWidget.setItemWidget(item, label)

    def _set_header_avatar(self, session):
        image_size = (45, 45)

        if session.session_type == ChatSessionType.PRIVATE and session.avatar:
            self.portrait_image.destroyImage()
            self.portrait_image.setImageInfo(
                qt_image.ImageLoadSource.TiebaPortrait,
                session.avatar.split('?', 1)[0],
                qt_image.ImageCoverType.RoundCover,
                image_size,
            )
            self.portrait_image.loadImage()
        elif session.session_type == ChatSessionType.CHATROOM and session.avatar:
            self.portrait_image.destroyImage()
            self.portrait_image.setImageInfo(
                qt_image.ImageLoadSource.HttpLink,
                session.avatar,
                qt_image.ImageCoverType.RoundCover,
                image_size,
            )
            self.portrait_image.loadImage()
        elif session.is_interaction:
            category = session.extra.get('category', '')
            pixmap = qt_image.get_pixmap_icon_from_file(f'ui/{category}me.png', image_size[0])
            self.label.setPixmap(pixmap)

    def _load_visible_images(self):
        rect = self.listWidget.viewport().contentsRect()
        start = self.listWidget.indexAt(rect.topLeft())
        end = self.listWidget.indexAt(rect.bottomLeft())
        if not start.isValid():
            return
        if not end.isValid():
            end = self.listWidget.model().index(self.listWidget.count() - 1)
        for row in range(start.row(), end.row() + 1):
            item = self.listWidget.item(row)
            self._adjust_message_item_height(item)
            widget = self.listWidget.itemWidget(item)
            if hasattr(widget, 'load_images'):
                widget.load_images()
            elif widget is not None:
                for child in widget.findChildren(QWidget):
                    if hasattr(child, 'load_images'):
                        child.load_images()

    def _update_send_button(self):
        has_text = bool(self.textEdit.toPlainText().strip())
        self.pushButton_3.setEnabled(
            has_text and self.current_session is not None and not self.current_session.is_interaction
        )

    def send_current_message(self):
        text = self.textEdit.toPlainText().strip()
        if not text or self.current_session is None:
            return
        self.pushButton_3.setEnabled(False)
        self.textEdit.setEnabled(False)

        session = self.current_session
        load_version = self._load_version
        if session.is_private:
            future = self.private_message_syncer.send_private_message(
                session.target_id,
                text,
            )
        elif session.is_chatroom and self._chatroom_worker is not None:
            future = self._chatroom_worker.send_message(text)
        else:
            self.textEdit.setEnabled(True)
            self._update_send_button()
            return

        def wait_result():
            try:
                result = future.result()
            except Exception as error:
                self._safe_emit('_sendFinished', None, error, load_version)
            else:
                self._safe_emit('_sendFinished', result, None, load_version)

        start_background_thread(wait_result)

    def _on_send_finished(self, result, error, load_version):
        if load_version != self._load_version:
            self.textEdit.setEnabled(True)
            self._update_send_button()
            return
        self.textEdit.setEnabled(True)
        if error is not None:
            self._show_error(get_exception_string(error))
            self._update_send_button()
            return

        self.textEdit.clear()

    def on_private_messages(self, messages):
        if self.current_session is None or not self.current_session.is_private:
            return
        if not any(
                message.session_key == self.current_session.key
                for message in messages
        ):
            return

        latest, has_more, cursor = self._store.get_messages_page(
            self.current_session.target_id
        )
        was_empty = not self._private_messages
        if was_empty:
            self._private_has_more = has_more
            self._private_cursor = cursor
            self._clear_message_widgets()
        existing = {
            self._message_key(message): message
            for message in self._private_messages
        }
        incoming_by_key = {
            self._message_key(message): message
            for message in messages
        }
        updated_keys = set()
        for key, loaded_message in existing.items():
            update = incoming_by_key.get(key)
            if update is None or loaded_message.is_read == update.is_read:
                continue
            loaded_message.is_read = update.is_read
            updated_keys.add(key)

        if updated_keys:
            for row in range(self.listWidget.count()):
                item = self.listWidget.item(row)
                if item.data(Qt.UserRole) not in updated_keys:
                    continue
                widget = self.listWidget.itemWidget(item)
                if isinstance(widget, ChatMessageWidget):
                    widget.update_read_status(
                        incoming_by_key[item.data(Qt.UserRole)].is_read
                    )

        new_messages = [
            message for message in latest
            if self._message_key(message) not in existing
        ]
        if new_messages:
            new_messages.sort(
                key=lambda message: (message.timestamp, message.message_id)
            )
            latest_loaded = (
                self._private_messages[-1]
                if self._private_messages
                else None
            )
            if latest_loaded is not None and (
                    new_messages[0].timestamp,
                    new_messages[0].message_id,
            ) < (latest_loaded.timestamp, latest_loaded.message_id):
                merged = self._private_messages + new_messages
                merged.sort(
                    key=lambda message: (message.timestamp, message.message_id)
                )
                self._private_messages = merged
                self._render_chat_messages(
                    self._private_messages,
                    show_sender=False,
                )
            else:
                self.listWidget.setUpdatesEnabled(False)
                try:
                    for message in new_messages:
                        item, widget = self._create_chat_message_item(
                            message,
                            show_sender=False,
                        )
                        self.listWidget.addItem(item)
                        self.listWidget.setItemWidget(item, widget)
                        self._adjust_message_item_height(item)
                        self._private_messages.append(message)
                finally:
                    self.listWidget.setUpdatesEnabled(True)
                    self._refresh_message_list_layout()
                self.listWidget.scrollToBottom()
                QTimer.singleShot(0, self._load_visible_images)
                if was_empty:
                    QTimer.singleShot(200, self._enable_private_scroll)
        if self.private_message_syncer is not None:
            self.private_message_syncer.mark_private_session_read(
                self.current_session.target_id
            )

    def show_more_menu(self):
        menu = base_ui.BaseQMenu(self)
        refresh_action = QAction('刷新会话', menu)
        refresh_action.triggered.connect(
            lambda: self.set_session(self.current_session, force=True)
        )
        menu.addAction(refresh_action)

        if self.current_session is not None and not self.independent:
            separate_action = QAction('在独立窗口打开', menu)
            separate_action.triggered.connect(self.open_independent_window)
            menu.addAction(separate_action)

        if self.current_session is not None and self.current_session.is_chatroom:
            unsubscribe = QAction('取消订阅此吧群', menu)
            unsubscribe.triggered.connect(self._confirm_unsubscribe)
            menu.addAction(unsubscribe)

        menu.exec(self.toolButton.mapToGlobal(self.toolButton.rect().bottomLeft()))

    def _confirm_unsubscribe(self):
        if self.current_session is None:
            return
        if MessageBox.warning(
                self,
                '确认要取消订阅吧群吗',
                '取消后该吧群会从左侧会话列表移除，聊天记录仍保留在贴吧云端。',
                MessageBox.Yes | MessageBox.No,
        ) == MessageBox.Yes:
            self.unsubscribeRequested.emit(self.current_session.target_id)
            self.detachRequested.emit(True)

    def open_independent_window(self):
        self.setParent(None)
        self.independent = True
        self.toolButton_2.hide()

        self.reset_theme()
        qt_window_mgr.add_window(self)

        self.detachRequested.emit(False)

    def _show_error(self, text):
        toast = top_toast_widget.ToastMessage(
            f'[聊天会话] {text}',
            icon_type=top_toast_widget.ToastIconType.ERROR,
        )
        self.toastRequested.emit(toast)
        self.loading_widget.hide()
