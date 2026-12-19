import os
import threading
import time

import requests
from PyQt5.QtCore import pyqtSignal, QEvent, Qt, QMimeData, QUrl, QByteArray, QSize, QBuffer, QIODevice, QFileInfo
from PyQt5.QtGui import QPixmap, QIcon, QDrag, QImage, QTransform, QMovie
from PyQt5.QtWidgets import QApplication, QFileDialog, QFileIconProvider

import publics.app_logger as logging
from publics import request_mgr, profile_mgr
from publics.base_ui_elements import top_toast_widget, base_ui

import consts
from ui import image_viewer


class NetworkImageViewer(base_ui.WindowBaseQWidget, image_viewer.Ui_Form):
    """图片查看器窗口，支持旋转缩放图片，以及保存"""
    updateImage = pyqtSignal(tuple)
    finishDownload = pyqtSignal(bool)
    gifLoaded = pyqtSignal(bytes)
    closed = pyqtSignal()

    start_pos = None
    isDraging = False

    originalImage = None

    downloadOk = False
    isResizing = False
    is_image_first_resize = True

    isGif = False
    gif_container = None

    round_angle = 0
    is_horizontal_mirror = False
    is_vertical_mirror = False

    def __init__(self, src):
        super().__init__()
        self.setupUi(self)
        self.reset_theme()

        self.src = src

        self.setWindowIcon(QIcon('ui/tieba_logo_small.png'))
        self.label.setText('图片加载中...')
        self.init_button_signals()
        self.init_top_toaster()

        self.toolButton_9.installEventFilter(self)
        self.scrollArea.viewport().installEventFilter(self)  # 重写事件过滤器

        self.updateImage.connect(self._resize_slot)
        self.spinBox.valueChanged.connect(self.resize_image)
        self.finishDownload.connect(self.update_download_state)
        self.gifLoaded.connect(self.show_gif)

        self.load_image()

    def eventFilter(self, source, event):
        if event.type() == QEvent.Type.Wheel and source is self.scrollArea.viewport():
            if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
                self.wheelEvent(event)  # 手动执行缩放事件
                return True  # 让qt忽略事件

        # 鼠标事件
        elif event.type() == QEvent.Type.MouseButtonPress and source is self.toolButton_9:
            self.start_pos = event.pos()
        elif event.type() == QEvent.Type.MouseMove and source is self.toolButton_9:
            self.on_img_drag_mouseMoveEvent(event)

        return super(NetworkImageViewer, self).eventFilter(source, event)  # 照常处理事件

    def wheelEvent(self, event):
        if event.modifiers() == Qt.KeyboardModifier.ControlModifier and self.downloadOk:
            if event.angleDelta().y() > 0:
                value = 10
            else:
                value = -10
            self.spinBox.setValue(self.spinBox.value() + value)

    def closeEvent(self, e):
        self.save_geometry_config()
        self.closed.emit()
        e.accept()

    def destroyEvent(self):
        try:
            self.show_movie.stop()
            if self.gif_container:
                self.gif_container.stop()
                self.gif_buffer.close()
                self.gif_byte_array.clear()
            del self.originalImage
            self.deleteLater()
        except:
            pass

    def on_img_drag_mouseMoveEvent(self, a0):
        if (a0.buttons()
                and Qt.MouseButton.LeftButton
                and self.downloadOk
                and self.start_pos):
            distance = (a0.pos() - self.start_pos).manhattanLength()

            timestr = time.strftime("%Y%m%d_%H%M%S", time.localtime(time.time()))
            temp_name = '{0}/{1}.{2}'.format(os.getenv('temp'),
                                             f'PictureDownload_{timestr}',
                                             'gif' if self.isGif else 'jpg')
            if distance >= QApplication.startDragDistance():
                self.isDraging = True
                self.reset_title()

                if self.isGif:
                    if not self.gif_byte_array.isNull():
                        with open(temp_name, 'wb') as file:
                            file.write(self.gif_byte_array.data())
                else:
                    if not self.originalImage.isNull():
                        self.originalImage.save(temp_name)

                mime_data = QMimeData()
                url = QUrl()
                fileinfo = QFileInfo(temp_name)
                provider = QFileIconProvider()

                icon = provider.icon(fileinfo)
                url.setUrl("file:///" + temp_name)
                mime_data.setUrls((url,))
                pixmap = icon.pixmap(35, 35)

                drag = QDrag(self)
                drag.setMimeData(mime_data)
                drag.setPixmap(pixmap)
                drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.LinkAction, Qt.DropAction.CopyAction)

                if os.path.isfile(temp_name):
                    os.remove(temp_name)

                self.isDraging = False
                self.reset_title()

    def reset_theme(self):
        super().reset_theme()
        self.frame.setStyleSheet('QToolButton{icon-size: 24px; border-radius: 8px;}')

        icon_color = profile_mgr.get_theme_policy_string()[1]
        self.toolButton.setIcon(QIcon(f'ui/icon_{icon_color}/rotate_90_degrees_ccw.png'))
        self.toolButton_2.setIcon(QIcon(f'ui/icon_{icon_color}/rotate_90_degrees_cw.png'))
        self.toolButton_3.setIcon(QIcon(f'ui/icon_{icon_color}/fit_screen.png'))
        self.toolButton_4.setIcon(QIcon(f'ui/icon_{icon_color}/flip_horizontal.png'))
        self.toolButton_5.setIcon(QIcon(f'ui/icon_{icon_color}/flip.png'))
        self.toolButton_6.setIcon(QIcon(f'ui/icon_{icon_color}/restart_alt.png'))
        self.toolButton_8.setIcon(QIcon(f'ui/icon_{icon_color}/content_copy.png'))
        self.toolButton_9.setIcon(QIcon(f'ui/icon_{icon_color}/save.png'))
        self.toolButton_10.setIcon(QIcon(f'ui/icon_{icon_color}/aspect_ratio.png'))

        self.set_gif_button_icon()

    def set_gif_button_icon(self):
        if not self.isGif:
            return

        icon_color = profile_mgr.get_theme_policy_string()[1]
        if self.gif_container.state() == QMovie.MovieState.Paused:
            self.toolButton_7.setToolTip('恢复 GIF 播放')
            self.toolButton_7.setIcon(QIcon(f'ui/icon_{icon_color}/play_arrow.png'))
        elif self.gif_container.state() == QMovie.MovieState.Running:
            self.toolButton_7.setIcon(QIcon(f'ui/icon_{icon_color}/pause.png'))
            self.toolButton_7.setToolTip('暂停 GIF 播放')

    def show_as_config(self):
        window_rect = profile_mgr.get_window_rects(type(self))
        if not window_rect:
            self.show()
            return

        if window_rect[4]:
            self.showMaximized()
        else:
            self.setGeometry(window_rect[0],
                             window_rect[1],
                             window_rect[2],
                             window_rect[3])
            self.show()

    def save_geometry_config(self):
        profile_mgr.add_window_rects(type(self),
                                     self.x() + 1, self.y() + 31,
                                     self.width(), self.height(),
                                     self.isMaximized())

    def init_top_toaster(self):
        self.top_toaster = top_toast_widget.TopToaster()
        self.top_toaster.setCoverWidget(self)

    def init_button_signals(self):
        self.toolButton.clicked.connect(self.transform_image_left)
        self.toolButton_2.clicked.connect(self.transform_image_right)
        self.toolButton_3.clicked.connect(self.resize_as_window_size)
        self.toolButton_10.clicked.connect(self.resize_as_origin_size)

        self.toolButton_4.clicked.connect(self.mirror_horizontally)
        self.toolButton_5.clicked.connect(self.mirror_vertically)

        self.toolButton_7.clicked.connect(self.pause_play_gif)
        self.toolButton_6.clicked.connect(self.reset_image)

        self.toolButton_8.clicked.connect(self.copy_image_to_clipboard)
        self.toolButton_9.clicked.connect(self.save_file)

    def mirror_vertically(self):
        self.is_vertical_mirror = not self.is_vertical_mirror
        self.resize_image()

    def mirror_horizontally(self):
        self.is_horizontal_mirror = not self.is_horizontal_mirror
        self.resize_image()

    def transform_image_left(self):
        self.round_angle += 90
        self.resize_image()

    def transform_image_right(self):
        self.round_angle += -90
        self.resize_image()

    def get_image_percent_by_window_size(self) -> float:
        if not self.originalImage:
            return 1

        is_wh_exchanged = int(self.round_angle / 90) % 2 != 0
        if is_wh_exchanged:
            # 用户翻转图片，导致实际显示的图片长宽与viewport相对来说相反
            width_percent = self.scrollArea.height() / self.originalImage.width()
            height_percent = self.scrollArea.width() / self.originalImage.height()
        else:
            width_percent = self.scrollArea.viewport().width() / self.originalImage.width()
            height_percent = self.scrollArea.viewport().height() / self.originalImage.height()

        final_percent = min(width_percent, height_percent) * self.devicePixelRatioF()

        return final_percent

    def resize_as_window_size(self):
        final_percent = int(self.get_image_percent_by_window_size() * 100)
        self.spinBox.setValue(final_percent)

    def resize_as_origin_size(self):
        self.spinBox.setValue(100)

    def reset_image(self):
        self.round_angle = 0
        self.is_vertical_mirror = False
        self.is_horizontal_mirror = False
        self.spinBox.setValue(100)
        self.resize_image()

    def reset_title(self):
        append_text = ''
        if self.isDraging:
            append_text += '[拖拽图片到外部] '
        if self.spinBox.value() != 100:
            append_text += f'[缩放 {self.spinBox.value()} %] '
        if self.round_angle != 0:
            if self.round_angle < 0:
                append_text += f'[逆时针旋转 {abs(self.round_angle)}°] '
            elif self.round_angle > 0:
                append_text += f'[顺时针旋转 {self.round_angle}°] '
        if self.is_horizontal_mirror:
            append_text += f'[水平翻转] '
        if self.is_vertical_mirror:
            append_text += f'[垂直翻转] '

        if append_text:
            self.setWindowTitle(f'{append_text} - 图片查看器')
        else:
            self.setWindowTitle('图片查看器')

    def _resize_slot(self, data):
        pixmap, rate = data[0], data[1]

        self.label.setPixmap(pixmap)
        if self.spinBox.value() != rate:
            self.spinBox.blockSignals(True)
            self.spinBox.setValue(rate)
            self.spinBox.blockSignals(False)

        self.toolButton_4.setChecked(self.is_horizontal_mirror)
        self.toolButton_5.setChecked(self.is_vertical_mirror)
        self.reset_title()

    def _resize_runner(self):
        self.isResizing = True

        self.load_image_data()
        result_image = self.originalImage
        ruler = (self.get_image_percent_by_window_size()
                 if self.is_image_first_resize
                 else self.spinBox.value() / 100)

        if not result_image.isNull():
            if self.round_angle != 0:
                result_image = result_image.transformed(QTransform().rotate(self.round_angle))
            if ruler != 1:
                nw = int(self.originalImage.width() * ruler)
                nh = int(self.originalImage.height() * ruler)
                if int(self.round_angle / 90) % 2 != 0:
                    # 交换图片长宽值以实现正确缩放
                    _ = nh
                    nh = nw
                    nw = _
                result_image = result_image.scaled(nw, nh,
                                                   Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation)
            result_image = result_image.mirrored(self.is_horizontal_mirror, self.is_vertical_mirror)

            pix = QPixmap.fromImage(result_image)
            pix.setDevicePixelRatio(self.devicePixelRatioF())
            self.updateImage.emit((pix, round(ruler * 100)))

            self.is_image_first_resize = False

        self.isResizing = False

    def resize_image(self):
        if not self.isResizing:
            if abs(self.round_angle) == 360:
                self.round_angle = 0

            thread = threading.Thread(target=self._resize_runner, daemon=True)
            thread.start()

    def load_image_data(self):
        if self.originalImage is not None:
            return

        image = QImage()
        self.originalImage = image

        success_flag = False
        try:
            response = requests.get(self.src, headers=request_mgr.header, verify=request_mgr.is_ssl_required(),
                                    timeout=consts.HTTP_TIMEOUT)
            if response.content:
                if response.headers['content-type'] == 'image/gif':
                    self.isGif = True
                    success_flag = True
                    self.gifLoaded.emit(response.content)
                elif self.originalImage.loadFromData(response.content):
                    success_flag = True
        except Exception as e:
            logging.log_exception(e)
        finally:
            self.finishDownload.emit(success_flag)

    def save_file(self):
        file_type_text = 'GIF 动图文件 (*.gif)' if self.isGif else 'JPG 图片文件 (*.jpg;*.jpeg)'

        path, tpe = QFileDialog.getSaveFileName(self, '保存图片', '', file_type_text)
        if path:
            try:
                if self.isGif:
                    if not self.gif_byte_array.isNull():
                        with open(path, 'wb') as file:
                            file.write(self.gif_byte_array.data())
                    else:
                        raise EOFError('gif image data is null')
                else:
                    if not self.originalImage.isNull():
                        self.originalImage.save(path)
                    else:
                        raise EOFError('static image data is null')
            except Exception as e:
                self.top_toaster.showToast(
                    top_toast_widget.ToastMessage(str(e), icon_type=top_toast_widget.ToastIconType.ERROR))
            else:
                self.top_toaster.showToast(
                    top_toast_widget.ToastMessage('文件保存成功', icon_type=top_toast_widget.ToastIconType.SUCCESS))

    def copy_image_to_clipboard(self):
        QApplication.clipboard().setPixmap(QPixmap.fromImage(self.originalImage))

        msg = top_toast_widget.ToastMessage('复制成功', icon_type=top_toast_widget.ToastIconType.SUCCESS)
        self.top_toaster.showToast(msg)

    def update_download_state(self, f):
        self.show_movie.stop()
        if not f:
            self.reset_title()
            self.label.clear()
            self.top_toaster.showToast(top_toast_widget.ToastMessage('图片加载失败，请重新加载试试',
                                                                     icon_type=top_toast_widget.ToastIconType.ERROR))
        else:
            self.downloadOk = True
            self.frame.setEnabled(True)

            if self.isGif:
                self.toolButton_8.setEnabled(False)
            else:
                self.toolButton_7.setVisible(False)

    def pause_play_gif(self):
        if not self.isGif:
            return

        if self.gif_container.state() == QMovie.MovieState.Paused:
            self.gif_container.setPaused(False)
        elif self.gif_container.state() == QMovie.MovieState.Running:
            self.gif_container.setPaused(True)

        self.set_gif_button_icon()

    def show_gif(self, gif_bytes):
        def on_frame_changed():
            self.originalImage = self.gif_container.currentImage()
            self.resize_image()

        def on_play_failed():
            self.downloadOk = False

            self.frame.setEnabled(False)
            self.label.clear()

            self.top_toaster.showToast(top_toast_widget.ToastMessage('GIF 播放失败，图片数据可能已损坏',
                                                                     icon_type=top_toast_widget.ToastIconType.ERROR))

        self.gif_byte_array = QByteArray(gif_bytes)
        self.gif_buffer = QBuffer(self.gif_byte_array)
        self.gif_buffer.open(QIODevice.OpenModeFlag.ReadOnly)

        self.gif_container = QMovie(self)
        self.gif_container.frameChanged.connect(on_frame_changed)
        self.gif_container.error.connect(on_play_failed)
        self.gif_container.setDevice(self.gif_buffer)
        self.gif_container.setCacheMode(QMovie.CacheMode.CacheAll)

        if self.gif_container.isValid():
            self.gif_container.jumpToFrame(0)
            self.gif_container.start()
        else:
            on_play_failed()

    def load_image(self):
        self.setWindowTitle(f'[加载中...] - 图片查看器')

        def set_pixmap():
            pixmap = self.show_movie.currentPixmap()
            pixmap.setDevicePixelRatio(self.devicePixelRatioF())
            self.label.setPixmap(pixmap)

        self.show_movie = QMovie('ui/loading_new.gif', QByteArray(b'gif'))
        self.show_movie.setScaledSize(QSize(int(100 * self.devicePixelRatioF()),
                                            int(100 * self.devicePixelRatioF())))
        self.show_movie.frameChanged.connect(set_pixmap)

        self.resize_image()
        self.show_movie.start()
