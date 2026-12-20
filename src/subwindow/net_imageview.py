import os
import threading
import time
from math import ceil

import requests
from PyQt5.QtCore import pyqtSignal, QEvent, Qt, QMimeData, QUrl, QByteArray, QSize, QPoint, QPointF, QRectF, QTimer, QBuffer, \
    QIODevice, QFileInfo
from PyQt5.QtGui import QPixmap, QIcon, QDrag, QImage, QPainter, QMovie, QWheelEvent, QMouseEvent
from PyQt5.QtWidgets import QApplication, QFileDialog, QFileIconProvider, QLabel

import publics.app_logger as logging
from publics import request_mgr, profile_mgr
from publics.base_ui_elements import top_toast_widget, base_ui

import consts
from ui import image_viewer


class Imagelabel(QLabel):
    """按当前尺寸绘制图片，避免为每个缩放比例生成位图"""

    def __init__(self, parent):
        super().__init__(parent)
        self._image = None
        self._angle = 0
        self._mirror_x = False
        self._mirror_y = False
        self._scale = 1

    def set_image(self, image, angle, mirror_x, mirror_y, scale):
        self._image = image
        self._angle = angle
        self._mirror_x = mirror_x
        self._mirror_y = mirror_y
        self._scale = scale
        self.update()

    def clear(self):
        self._image = None
        super().clear()

    def paintEvent(self, event):
        if self._image is None:
            super().paintEvent(event)
            return

        width = self._image.width() * self._scale
        height = self._image.height() * self._scale
        if int(self._angle / 90) % 2:
            display_width, display_height = height, width
        else:
            display_width, display_height = width, height

        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        transform = painter.deviceTransform()
        origin = QPointF((self.width() - display_width) / 2, (self.height() - display_height) / 2)
        # 对齐设备像素，避免分数 DPI 下原始比例发生插值
        device_origin = transform.map(origin)
        inverse, invertible = transform.inverted()
        if invertible:
            origin = inverse.map(QPointF(round(device_origin.x()), round(device_origin.y())))
        painter.translate(origin.x() + display_width / 2, origin.y() + display_height / 2)
        painter.scale(-1 if self._mirror_x else 1, -1 if self._mirror_y else 1)
        painter.rotate(self._angle)
        painter.drawImage(QRectF(-width / 2, -height / 2, width, height), self._image)
        painter.end()


class NetworkImageViewer(base_ui.WindowBaseQWidget, image_viewer.Ui_Form):
    """图片查看器窗口，支持旋转缩放图片，以及保存"""
    finishDownload = pyqtSignal(bool)
    gifLoaded = pyqtSignal(bytes)
    closed = pyqtSignal()

    start_pos = None
    isDraging = False

    originalImage = None

    downloadOk = False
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
        self._pan_last_pos = None
        self._image_displayed = False
        self._dpi_window = None
        self._dpi_screen = None

        old_label = self.label
        self.label = Imagelabel(old_label.parentWidget())
        self.label.setObjectName(old_label.objectName())
        self.label.setFont(old_label.font())
        self.label.setAlignment(old_label.alignment())
        self.gridLayout.replaceWidget(old_label, self.label)
        old_label.hide()
        old_label.destroy()
        old_label.deleteLater()

        self.setWindowIcon(QIcon('ui/tieba_logo_small.png'))
        self.label.setText('图片加载中...')
        self.init_button_signals()
        self.init_top_toaster()

        self.toolButton_9.installEventFilter(self)
        for widget in (self.scrollArea.viewport(), self.scrollAreaWidgetContents, self.label):
            widget.installEventFilter(self)
        self.gridLayout.setAlignment(self.label, Qt.AlignmentFlag.AlignCenter)
        self.scrollArea.horizontalScrollBar().rangeChanged.connect(self._update_pan_cursor)
        self.scrollArea.verticalScrollBar().rangeChanged.connect(self._update_pan_cursor)

        self.spinBox.valueChanged.connect(self.on_zoom_changed)
        self.finishDownload.connect(self.update_download_state)
        self.gifLoaded.connect(self.show_gif)

        self.load_image()

    def eventFilter(self, source, event):
        if source is self.toolButton_9:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.start_pos = event.pos()
            elif event.type() == QEvent.Type.MouseMove:
                self.on_img_drag_mouseMoveEvent(event)
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self.start_pos = None
        elif source in (self.scrollArea.viewport(),):
            if event.type() == QEvent.Type.Wheel:
                self.on_image_scale_wheelEvent(event)
                return True
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if self.downloadOk and self._can_pan():
                    self._pan_last_pos = self.scrollArea.viewport().mapFromGlobal(event.globalPos())
                    self._update_pan_cursor()
                    return True
            elif event.type() == QEvent.Type.MouseMove and self._pan_last_pos is not None:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    self.on_pixmap_move_mouseMoveEvent(event)
                    return True
                self._finish_pan()
            elif event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                if self._pan_last_pos is not None:
                    self._finish_pan()
                    return True
            elif event.type() == QEvent.Type.UngrabMouse and self._pan_last_pos is not None:
                self._finish_pan()

        return super().eventFilter(source, event)

    def showEvent(self, event):
        super().showEvent(event)
        window = self.windowHandle()
        if window is not None and window is not self._dpi_window:
            self._dpi_window = window
            window.screenChanged.connect(self._on_screen_changed)
            self._watch_screen(window.screen())
        if self.is_image_first_resize:
            QTimer.singleShot(0, self.resize_image)

    def _watch_screen(self, screen):
        if screen is self._dpi_screen:
            return
        if self._dpi_screen is not None:
            try:
                self._dpi_screen.logicalDotsPerInchChanged.disconnect(self._on_dpi_changed)
            except RuntimeError:
                pass
        self._dpi_screen = screen
        if screen is not None:
            screen.logicalDotsPerInchChanged.connect(self._on_dpi_changed)

    def _on_screen_changed(self, screen):
        self._watch_screen(screen)
        self._on_dpi_changed()

    def _on_dpi_changed(self, *args):
        QTimer.singleShot(0, self._resize_for_dpi)

    def _resize_for_dpi(self):
        if self._image_displayed:
            self.resize_image(self._get_view_anchor(self.scrollArea.viewport().rect().center()))

    def closeEvent(self, e):
        self.save_geometry_config()
        self.closed.emit()
        e.accept()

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
        if (a0.buttons() & Qt.MouseButton.LeftButton
                and self.downloadOk
                and self.start_pos is not None):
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
                self.start_pos = None
                self.reset_title()

    def _can_pan(self):
        return (self.scrollArea.horizontalScrollBar().maximum() > self.scrollArea.horizontalScrollBar().minimum()
                or self.scrollArea.verticalScrollBar().maximum() > self.scrollArea.verticalScrollBar().minimum())

    def _update_pan_cursor(self, *args):
        viewport = self.scrollArea.viewport()
        if self._pan_last_pos is not None:
            viewport.setCursor(Qt.CursorShape.ClosedHandCursor)
        elif self.downloadOk and self._can_pan():
            viewport.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            viewport.unsetCursor()

    def _finish_pan(self):
        self._pan_last_pos = None
        self._update_pan_cursor()

    def on_pixmap_move_mouseMoveEvent(self, a0: QMouseEvent):
        if self._pan_last_pos is None:
            return

        pos = self.scrollArea.viewport().mapFromGlobal(a0.globalPos())
        delta = self._pan_last_pos - pos
        self._pan_last_pos = pos
        horizontal = self.scrollArea.horizontalScrollBar()
        vertical = self.scrollArea.verticalScrollBar()
        horizontal.setValue(horizontal.value() + delta.x())
        vertical.setValue(vertical.value() + delta.y())

    def on_image_scale_wheelEvent(self, a0: QWheelEvent):
        if not self.downloadOk:
            return

        delta_value = 15
        delta_value = (round(delta_value / 3)
                       if a0.modifiers() == Qt.KeyboardModifier.ControlModifier
                       else delta_value)
        value = (delta_value if a0.angleDelta().y() > 0 else -delta_value) + self.spinBox.value()

        pos = self.scrollArea.viewport().mapFromGlobal(a0.globalPos())
        anchor = self._get_view_anchor(pos)

        self.spinBox.blockSignals(True)
        self.spinBox.setValue(value)
        self.spinBox.blockSignals(False)

        self.resize_image(anchor)

    def _get_view_anchor(self, pos):
        if not self._image_displayed:
            return None

        viewport = self.scrollArea.viewport()
        image_pos = self.label.mapFrom(viewport, pos)
        pos = QPoint(pos)
        x = image_pos.x() / self.label.width()
        y = image_pos.y() / self.label.height()
        if not 0 <= x < 1:
            x = 0.5
            pos.setX(viewport.rect().center().x())
        if not 0 <= y < 1:
            y = 0.5
            pos.setY(viewport.rect().center().y())

        return (x, y, pos)

    def on_zoom_changed(self, value):
        self.resize_image(self._get_view_anchor(self.scrollArea.viewport().rect().center()))

    def set_gif_button_icon(self):
        icon_color = profile_mgr.get_theme_policy_string()[1]

        if not self.isGif:
            self.toolButton_7.setToolTip('')
            self.toolButton_7.setIcon(QIcon(f'ui/icon_{icon_color}/play_arrow.png'))
            return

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
        if self.originalImage is None or self.originalImage.isNull():
            return 1

        width, height = self.originalImage.width(), self.originalImage.height()
        if int(self.round_angle / 90) % 2:
            width, height = height, width

        viewport = self.scrollArea.viewport()
        width_percent = viewport.width() / width
        height_percent = viewport.height() / height
        final_percent = min(width_percent, height_percent) * self.devicePixelRatioF()
        return final_percent

    def resize_as_window_size(self):
        final_percent = max(1, int(self.get_image_percent_by_window_size() * 100))
        if final_percent < self.spinBox.minimum():
            self.spinBox.setMinimum(final_percent)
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
            append_text = append_text[:-1]
            self.setWindowTitle(f'{append_text} - 图片查看器')
        else:
            self.setWindowTitle('图片查看器')

    def resize_image(self, anchor=None):
        if self.originalImage is None or self.originalImage.isNull():
            return

        if self.is_image_first_resize:
            if not self.isVisible():
                return
            percent = max(1, int(self.get_image_percent_by_window_size() * 100))
            self.spinBox.blockSignals(True)
            if percent < self.spinBox.minimum():
                self.spinBox.setMinimum(percent)
            self.spinBox.setValue(percent)
            self.spinBox.blockSignals(False)
            self.is_image_first_resize = False

        if abs(self.round_angle) == 360:
            self.round_angle = 0

        width, height = self.originalImage.width(), self.originalImage.height()
        if int(self.round_angle / 90) % 2:
            width, height = height, width
        # Qt 控件使用逻辑像素，缩放比例按设备像素计算
        scale = self.spinBox.value() / 100 / self.devicePixelRatioF()
        size = QSize(max(1, ceil(width * scale)), max(1, ceil(height * scale)))

        self.label.set_image(self.originalImage, self.round_angle,
                             self.is_horizontal_mirror, self.is_vertical_mirror, scale)
        if not self._image_displayed or self.label.size() != size:
            self.label.setFixedSize(size)
            self.scrollAreaWidgetContents.setMinimumSize(size)
            self.scrollAreaWidgetContents.resize(size.expandedTo(self.scrollArea.viewport().size()))
            self.gridLayout.activate()
            self._image_displayed = True

        if anchor is not None:
            x, y, pos = anchor
            origin = self.label.mapTo(self.scrollArea.viewport(), QPoint(0, 0))
            horizontal = self.scrollArea.horizontalScrollBar()
            vertical = self.scrollArea.verticalScrollBar()
            horizontal.setValue(horizontal.value() + round(origin.x() + x * size.width() - pos.x()))
            vertical.setValue(vertical.value() + round(origin.y() + y * size.height() - pos.y()))

        self.toolButton_4.setChecked(self.is_horizontal_mirror)
        self.toolButton_5.setChecked(self.is_vertical_mirror)
        self.reset_title()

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

            if self.isGif:
                self.toolButton_8.setVisible(False)
            else:
                self.toolButton_7.setVisible(False)
            self.frame.setEnabled(True)
            self.resize_image()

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
            self.set_gif_button_icon()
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

        self.show_movie.start()
        threading.Thread(target=self.load_image_data, daemon=True).start()
