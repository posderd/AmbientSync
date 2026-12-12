"""
ui_widgets.py (AmbientSync v3.3.0)
High-craft PySide6 3D studio components:
  - ObsidianStudioCanvas: neutral obsidian studio backdrop with spotlight and subtle
    architectural contours (no stray corner sparkle).
  - BrandLogoWidget: renders the official AmbientSync "AS" rounded-square logo PNG.
  - Laptop3DPreviewWidget: displays the 3D laptop with the AmbientSync "AS" emblem
    on the display glass (replacing TUF) and live true-RGBA RGB keyboard illumination,
    or seamlessly displays any downloaded official/custom laptop PNG with live studio
    RGB aura & desk reflection.
  - ChamferedSyncButton: compact, centered (248x74) translucent frosted emerald glass
    chamfered power switch with vector power symbol, thin metallic rim, subtle glow,
    and tactile press travel.
  - BentoCard, CardIconWidget, GradientTitleLabel, RegionPillButton, Tactile3DButton,
    SegmentedLedBar, Amber3DSlider, AmberRadioButton, AmberToggleSwitch.
"""

from __future__ import annotations

import colorsys
import math
import os
import sys
from typing import Optional

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)


def get_asset_path(filename: str) -> str:
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        for base in (getattr(sys, "_MEIPASS", ""), os.path.join(exe_dir, "_internal"), exe_dir):
            if base:
                candidate = os.path.join(base, "assets", filename)
                if os.path.exists(candidate):
                    return candidate
        return os.path.join(exe_dir, "_internal", "assets", filename)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", filename)


def boost_preview_rgb(r: int, g: int, b: int, min_val: float = 0.50) -> tuple[int, int, int]:
    """Lifts dark ambient colors slightly for clear visual LED/reflection preview while preserving hue."""
    h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
    if v < 0.03:
        return (28, 30, 34)
    v_out = max(v, min_val)
    s_out = min(1.0, s * 1.15)
    rr, gg, bb = colorsys.hsv_to_rgb(h, s_out, v_out)
    return (int(rr * 255), int(gg * 255), int(bb * 255))


# =============================================================================
# 3D Obsidian Studio Background Canvas (Clean — No Stray Corner Star)
# =============================================================================
class ObsidianStudioCanvas(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = float(self.width())
        h = float(self.height())

        # Deep neutral obsidian gradient
        bg = QLinearGradient(0, 0, 0, h)
        bg.setColorAt(0.0, QColor("#0E0E10"))
        bg.setColorAt(0.5, QColor("#0B0B0D"))
        bg.setColorAt(1.0, QColor("#09090B"))
        p.fillRect(self.rect(), bg)

        # Subtle warm studio spotlight behind the laptop
        spot = QRadialGradient(w * 0.21, h * 0.27, w * 0.34)
        spot.setColorAt(0.0, QColor(255, 224, 175, 16))
        spot.setColorAt(0.5, QColor(145, 150, 165, 7))
        spot.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(spot)
        p.drawRect(self.rect())

        # Subtle dark architectural contour geometry behind left column
        p.save()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 10), 1.2))
        lx, ly = w * 0.035, h * 0.09
        lw, lh = w * 0.34, h * 0.31
        p.drawPolygon(QPolygonF([
            QPointF(lx, ly),
            QPointF(lx + lw * 0.78, ly),
            QPointF(lx + lw, ly + lh * 0.28),
            QPointF(lx + lw * 0.85, ly + lh),
            QPointF(lx + lw * 0.14, ly + lh),
            QPointF(lx, ly + lh * 0.72),
        ]))
        p.drawPolygon(QPolygonF([
            QPointF(lx + 16, ly + 16),
            QPointF(lx + lw * 0.72, ly + 16),
            QPointF(lx + lw * 0.88, ly + lh * 0.36),
            QPointF(lx + lw * 0.76, ly + lh - 16),
            QPointF(lx + 16, ly + lh - 16),
        ]))

        # Subtle diagonal architectural lines behind lower-left (visible softly through translucent ON button)
        p.setPen(QPen(QColor(255, 255, 255, 8), 1.0))
        for k in range(3):
            y_off = h * 0.60 + k * 28.0
            p.drawLine(QPointF(w * 0.02, y_off + 24), QPointF(w * 0.39, y_off - 14))

        # Sweeping subtle curves across right half
        p.setPen(QPen(QColor(255, 255, 255, 6), 1.0))
        for offset in (0.0, 44.0, 88.0):
            path = QPainterPath()
            path.moveTo(w * 0.36, h * 0.96 - offset)
            path.cubicTo(
                w * 0.58, h * 0.72 - offset,
                w * 0.78, h * 0.82 - offset,
                w * 1.02, h * 0.45 - offset,
            )
            p.drawPath(path)
        p.restore()


# =============================================================================
# Official AmbientSync "AS" Header Logo Widget
# =============================================================================
class BrandLogoWidget(QWidget):
    def __init__(self, size: int = 26, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._pm: Optional[QPixmap] = None
        logo_path = get_asset_path("ambientsync_logo.png")
        if os.path.exists(logo_path):
            pm = QPixmap(logo_path)
            if not pm.isNull():
                self._pm = pm

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        if self._pm is not None:
            p.drawPixmap(self.rect(), self._pm)
        else:
            grad = QLinearGradient(0, 0, self.width(), self.height())
            grad.setColorAt(0.0, QColor("#22D3EE"))
            grad.setColorAt(1.0, QColor("#EC4899"))
            p.setPen(Qt.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(self.rect(), 6, 6)


# =============================================================================
# Crisp Custom QPainter Vector Icons
# =============================================================================
class CardIconWidget(QWidget):
    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        self.setFixedSize(18, 18)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        if self._kind == "region":
            p.setPen(QPen(QColor("#E3655B"), 1.5))
            p.setBrush(QColor(227, 101, 91, 38))
            p.drawRoundedRect(QRectF(2.0, 3.0, 14.0, 11.0), 2.5, 2.5)
            p.setPen(QPen(QColor("#F39A8E"), 1.2))
            p.drawLine(QPointF(6.5, 16.0), QPointF(11.5, 16.0))
            p.setBrush(QColor("#E3655B"))
            p.setPen(Qt.NoPen)
            p.drawRect(QRectF(4.5, 5.5, 5.5, 4.5))
        elif self._kind == "tuning":
            pen = QPen(QColor("#D8A054"), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            p.setPen(pen)
            p.drawLine(QPointF(3.0, 6.0), QPointF(14.5, 6.0))
            p.drawLine(QPointF(11.5, 3.5), QPointF(14.5, 6.0))
            p.drawLine(QPointF(11.5, 8.5), QPointF(14.5, 6.0))
            p.drawLine(QPointF(15.0, 12.5), QPointF(3.5, 12.5))
            p.drawLine(QPointF(6.5, 10.0), QPointF(3.5, 12.5))
            p.drawLine(QPointF(6.5, 15.0), QPointF(3.5, 12.5))
        elif self._kind == "telemetry":
            p.setPen(QPen(QColor("#E09B38"), 1.5))
            p.setBrush(QColor(224, 155, 56, 26))
            p.drawEllipse(QRectF(2.0, 2.0, 14.0, 14.0))
            p.setPen(QPen(QColor("#F5C065"), 1.5, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(9.0, 9.5), QPointF(12.8, 5.8))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#F5C065"))
            p.drawEllipse(QPointF(9.0, 9.5), 1.6, 1.6)
        elif self._kind == "behavior":
            p.setPen(QPen(QColor("#D8A054"), 1.4))
            p.setBrush(QColor(216, 160, 84, 24))
            p.drawRoundedRect(QRectF(2.2, 2.8, 13.6, 12.4), 2.5, 2.5)
            p.drawLine(QPointF(2.5, 6.5), QPointF(15.5, 6.5))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#E8B464"))
            p.drawRect(QRectF(4.8, 8.8, 8.4, 1.5))
            p.drawRect(QRectF(4.8, 11.6, 5.5, 1.5))
        elif self._kind == "sync":
            p.setPen(QPen(QColor("#DF6A5E"), 1.5))
            p.setBrush(QColor(223, 106, 94, 30))
            p.drawRoundedRect(QRectF(2.2, 3.2, 13.6, 11.4), 2.5, 2.5)
            p.setPen(QPen(QColor("#F2A86B"), 1.3))
            p.drawRect(QRectF(5.2, 6.0, 7.6, 5.6))
        elif self._kind == "gear":
            cx, cy = 9.0, 9.0
            p.setPen(QPen(QColor("#B0B6C4"), 1.4))
            p.setBrush(Qt.NoBrush)
            for i in range(8):
                ang = i * math.pi / 4.0
                p.drawLine(
                    QPointF(cx + math.cos(ang) * 5.0, cy + math.sin(ang) * 5.0),
                    QPointF(cx + math.cos(ang) * 7.2, cy + math.sin(ang) * 7.2),
                )
            p.setBrush(QColor("#141416"))
            p.drawEllipse(QPointF(cx, cy), 4.6, 4.6)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#B0B6C4"))
            p.drawEllipse(QPointF(cx, cy), 1.7, 1.7)


# =============================================================================
# 3D Machined Metallic Gold Title Label
# =============================================================================
class GradientTitleLabel(QWidget):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._text = text
        self.setFixedHeight(28)

    def setText(self, text: str) -> None:
        self._text = text
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)

        font = QFont("Segoe UI", 15, QFont.Black)
        font.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
        fm = QFontMetrics(font)
        pt = 15
        while fm.horizontalAdvance(self._text) > self.width() - 10 and pt > 10:
            pt -= 1
            font.setPointSize(pt)
            fm = QFontMetrics(font)

        p.setFont(font)
        rect = QRectF(0, 0, self.width(), self.height())

        p.setPen(QColor(0, 0, 0, 180))
        p.drawText(rect.translated(0, 2), Qt.AlignCenter, self._text)

        text_w = fm.horizontalAdvance(self._text)
        x = (self.width() - text_w) * 0.5
        y = (self.height() + fm.ascent() - fm.descent()) * 0.5
        path = QPainterPath()
        path.addText(QPointF(x, y), font, self._text)

        grad = QLinearGradient(0, y - fm.ascent(), 0, y)
        grad.setColorAt(0.0, QColor("#FCE3AE"))
        grad.setColorAt(0.48, QColor("#EBB35B"))
        grad.setColorAt(1.0, QColor("#B97922"))
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawPath(path)


# =============================================================================
# 3D Laptop Showcase with AmbientSync "AS" Screen Logo & Live RGB Keycap Glow
# =============================================================================
class Laptop3DPreviewWidget(QWidget):
    """
    Renders the 3D laptop with the AmbientSync "AS" gradient logo on the display
    glass (replacing TUF) and live real-time RGB keycap compositing, OR displays
    an officially downloaded / user-selected laptop PNG with studio RGB aura &
    desk reflection.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rgb = (224, 146, 27)
        self._sync_on = True

        self._official_pm: Optional[QPixmap] = None
        self._status_hint: str = ""

        self._fallback_base: Optional[QPixmap] = None
        self._fallback_glow_rgba: Optional[QImage] = None
        self._as_mark_pm: Optional[QPixmap] = None
        self._tinted_cache: Optional[QPixmap] = None
        self._tinted_key: tuple[int, int, int] = (-1, -1, -1)

        base_path = get_asset_path("laptop_base.png")
        glow_path = get_asset_path("laptop_kb_glow.png")
        mark_path = get_asset_path("ambientsync_mark.png")
        if os.path.exists(base_path):
            self._fallback_base = QPixmap(base_path)
        if os.path.exists(glow_path):
            self._fallback_glow_rgba = QImage(glow_path).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if os.path.exists(mark_path):
            self._as_mark_pm = QPixmap(mark_path)

        self.setMinimumSize(300, 174)
        self.setMaximumHeight(194)

    def set_official_image(self, image_path: Optional[str], status_hint: str = "") -> None:
        self._status_hint = status_hint
        if image_path and os.path.exists(image_path):
            pm = QPixmap(image_path)
            if not pm.isNull():
                self._official_pm = pm
                self.update()
                return
        self._official_pm = None
        self.update()

    def set_status_hint(self, hint: str) -> None:
        self._status_hint = hint
        self.update()

    def set_live_color(self, r: int, g: int, b: int, sync_on: bool = True) -> None:
        if (r, g, b) != self._rgb or sync_on != self._sync_on:
            self._rgb = (r, g, b)
            self._sync_on = sync_on
            self.update()

    def _get_tinted_fallback_glow(self, r: int, g: int, b: int) -> Optional[QPixmap]:
        if self._fallback_glow_rgba is None:
            return None
        key = (r // 4 * 4, g // 4 * 4, b // 4 * 4)
        if self._tinted_cache is not None and key == self._tinted_key:
            return self._tinted_cache

        tinted = self._fallback_glow_rgba.copy()
        tp = QPainter(tinted)
        tp.setCompositionMode(QPainter.CompositionMode_SourceIn)
        tp.fillRect(tinted.rect(), QColor(r, g, b, 255))
        tp.end()

        self._tinted_cache = QPixmap.fromImage(tinted)
        self._tinted_key = key
        return self._tinted_cache

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        w = float(self.width())
        h = float(self.height())
        cx = w * 0.5
        pr, pg, pb = boost_preview_rgb(*self._rgb, min_val=0.52) if self._sync_on else (55, 60, 68)

        using_official = self._official_pm is not None and not self._official_pm.isNull()
        active_pm = self._official_pm if using_official else self._fallback_base

        if active_pm is not None and not active_pm.isNull():
            aspect = active_pm.width() / max(1.0, float(active_pm.height()))
        else:
            aspect = 468.0 / 340.0

        max_h = h - 22.0
        max_w = w - 20.0
        target_h = max_h
        target_w = target_h * aspect
        if target_w > max_w:
            target_w = max_w
            target_h = target_w / aspect

        tx = cx - target_w * 0.5
        ty = (h - target_h) * 0.5 - 4.0
        target_rect = QRectF(tx, ty, target_w, target_h)

        # 1. Live 3D studio ambient RGB aura behind the laptop
        if self._sync_on:
            aura = QRadialGradient(cx, ty + target_h * 0.58, max(target_w, target_h) * 0.56)
            aura.setColorAt(0.0, QColor(pr, pg, pb, 64))
            aura.setColorAt(0.50, QColor(pr, pg, pb, 18))
            aura.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(aura)
            p.drawEllipse(QRectF(tx - 30, ty - 4, target_w + 60, target_h + 24))

        # 2. Grounded 3D studio desk contact shadow + subtle live RGB floor reflection
        shadow = QRadialGradient(cx, ty + target_h * 0.96, target_w * 0.56)
        shadow.setColorAt(0.0, QColor(0, 0, 0, 220))
        shadow.setColorAt(0.65, QColor(0, 0, 0, 95))
        shadow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(shadow)
        p.drawEllipse(QRectF(tx - 16, ty + target_h * 0.85, target_w + 32, 30))

        if self._sync_on:
            desk_glow = QRadialGradient(cx, ty + target_h * 0.98, target_w * 0.44)
            desk_glow.setColorAt(0.0, QColor(pr, pg, pb, 82))
            desk_glow.setColorAt(0.60, QColor(pr, pg, pb, 20))
            desk_glow.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setBrush(desk_glow)
            p.drawEllipse(QRectF(tx + target_w * 0.06, ty + target_h * 0.88, target_w * 0.88, 22))

        # 3. Draw official downloaded PNG OR built-in 3D laptop with AmbientSync "AS" display emblem
        if using_official and self._official_pm is not None:
            p.drawPixmap(target_rect.toRect(), self._official_pm)
        elif self._fallback_base is not None:
            p.drawPixmap(target_rect.toRect(), self._fallback_base)

            scr_rect = QRectF(
                tx + target_w * 0.155,
                ty + target_h * 0.068,
                target_w * 0.690,
                target_h * 0.545,
            )
            if self._sync_on:
                refl = QLinearGradient(0, scr_rect.bottom() - scr_rect.height() * 0.42, 0, scr_rect.bottom())
                refl.setColorAt(0.0, QColor(0, 0, 0, 0))
                refl.setColorAt(1.0, QColor(pr, pg, pb, 38))
                p.setBrush(refl)
                p.setPen(Qt.NoPen)
                p.drawRect(scr_rect)


            # True-RGBA live RGB keycap illumination (strictly keycaps only!)
            if self._sync_on:
                tinted = self._get_tinted_fallback_glow(pr, pg, pb)
                if tinted is not None:
                    p.save()
                    p.setCompositionMode(QPainter.CompositionMode_Plus)
                    p.setOpacity(0.96)
                    p.drawPixmap(target_rect.toRect(), tinted)
                    p.restore()

        if self._status_hint:
            hint_font = QFont("Segoe UI", 8)
            p.setFont(hint_font)
            p.setPen(QColor(180, 185, 195, 140))
            p.drawText(QRectF(0, h - 16, w, 15), Qt.AlignCenter, self._status_hint)


# =============================================================================
# 3D Machined Glassmorphic Bento Card
# =============================================================================
class BentoCard(QFrame):
    def __init__(self, icon_kind: str, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent; border: none;")

        self.card_layout = QVBoxLayout(self)
        self.card_layout.setContentsMargins(18, 13, 18, 14)
        self.card_layout.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(9)
        hdr.addWidget(CardIconWidget(icon_kind))
        ttl = QLabel(title)
        ttl.setStyleSheet(
            "color: #F2F4F8; font-size: 13px; font-weight: 600; "
            "background: transparent; border: none;"
        )
        hdr.addWidget(ttl)
        hdr.addStretch()
        self.card_layout.addLayout(hdr)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        rect = QRectF(3.0, 2.0, self.width() - 6.0, self.height() - 6.0)
        radius = 12.0

        for dy, spread, alpha in ((4.0, 2.5, 95), (2.0, 1.0, 120)):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, alpha))
            p.drawRoundedRect(
                rect.adjusted(-spread, dy - spread * 0.4, spread, dy + spread),
                radius + spread,
                radius + spread,
            )

        fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
        fill.setColorAt(0.0, QColor("#1A1A1D"))
        fill.setColorAt(0.22, QColor("#151517"))
        fill.setColorAt(1.0, QColor("#111113"))
        p.setPen(QPen(QColor("#27272B"), 1.0))
        p.setBrush(fill)
        p.drawRoundedRect(rect, radius, radius)

        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect.adjusted(0.8, 0.8, -0.8, -0.8), radius - 0.8, radius - 0.8)
        p.setClipPath(clip)
        spec = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.top())
        spec.setColorAt(0.0, QColor(255, 255, 255, 8))
        spec.setColorAt(0.35, QColor(255, 255, 255, 36))
        spec.setColorAt(0.65, QColor(255, 255, 255, 30))
        spec.setColorAt(1.0, QColor(255, 255, 255, 6))
        p.setPen(QPen(spec, 1.2))
        p.drawLine(QPointF(rect.left() + 8, rect.top() + 1.0), QPointF(rect.right() - 8, rect.top() + 1.0))
        p.restore()


# =============================================================================
# Compact Centered Chamfered Translucent Emerald ON / OFF Button (Exact Mockup)
# =============================================================================
class ChamferedSyncButton(QAbstractButton):
    """
    Sleek compact centered chamfered power switch (252 x 74 px) with translucent
    frosted emerald glass fill, refined thin metallic gold-emerald chamfer bezel,
    crisp vector power glyph next to 'ON'/'OFF', and subtle tactile press travel.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(256, 76)
        self._hovered = False

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    @staticmethod
    def _chamfer_path(rect: QRectF, cut: float) -> QPainterPath:
        x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
        path = QPainterPath()
        path.moveTo(x0 + cut, y0)
        path.lineTo(x1 - cut, y0)
        path.lineTo(x1, y0 + cut)
        path.lineTo(x1, y1 - cut)
        path.lineTo(x1 - cut, y1)
        path.lineTo(x0 + cut, y1)
        path.lineTo(x0, y1 - cut)
        path.lineTo(x0, y0 + cut)
        path.closeSubpath()
        return path

    @staticmethod
    def _draw_power_icon(p: QPainter, cx: float, cy: float, radius: float, color: QColor) -> None:
        p.save()
        pen = QPen(color, 2.1, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        arc_rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)
        # Qt angles are in 1/16th of a degree; leave a crisp gap at top (12 o'clock)
        p.drawArc(arc_rect, 128 * 16, 284 * 16)
        p.drawLine(QPointF(cx, cy - radius - 1.2), QPointF(cx, cy - 0.6))
        p.restore()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        down = self.isDown()
        dy = 1.4 if down else 0.0
        rect = QRectF(7.0, 5.5 + dy, self.width() - 14.0, self.height() - 12.0)
        checked = self.isChecked()

        # 1. Clean drop shadow
        if not down:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 155))
            p.drawPath(self._chamfer_path(rect.translated(0, 3.0), 9.0))

        # 2. Refined tight emerald-gold rim glow (half the old heavy bloom)
        if checked:
            for spread, alpha in ((4.2, 16), (2.2, 30)):
                halo = self._chamfer_path(rect.adjusted(-spread, -spread, spread, spread), 9.5 + spread * 0.35)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(66, 200, 142, alpha))
                p.drawPath(halo)

        outer_path = self._chamfer_path(rect, 9.0)
        inner_rect = rect.adjusted(3.2, 3.2, -3.2, -3.2)
        inner_path = self._chamfer_path(inner_rect, 6.5)

        if checked:
            # Thin surgical chamfered metallic rim (gold-to-emerald sheen matching mockup)
            bevel = QLinearGradient(0, rect.top(), 0, rect.bottom())
            bevel.setColorAt(0.0, QColor("#E2C686"))
            bevel.setColorAt(0.5, QColor("#6BB38E"))
            bevel.setColorAt(1.0, QColor("#9C824A"))
            p.setPen(QPen(bevel, 1.5))
            p.setBrush(QColor(12, 20, 17, 135))
            p.drawPath(outer_path)

            # Translucent frosted emerald glass interior
            core = QRadialGradient(inner_rect.center().x(), inner_rect.center().y() - 6, inner_rect.width() * 0.60)
            if self._hovered:
                core.setColorAt(0.0, QColor(42, 162, 114, 138))
                core.setColorAt(0.68, QColor(20, 102, 70, 120))
                core.setColorAt(1.0, QColor(12, 56, 40, 152))
            else:
                core.setColorAt(0.0, QColor(34, 140, 96, 126))
                core.setColorAt(0.68, QColor(17, 88, 60, 112))
                core.setColorAt(1.0, QColor(10, 46, 33, 145))

            p.setPen(QPen(QColor(140, 245, 200, 68), 0.9))
            p.setBrush(core)
            p.drawPath(inner_path)

            # Frosted top glass reflection sheen
            p.save()
            p.setClipPath(inner_path)
            sheen = QLinearGradient(0, inner_rect.top(), 0, inner_rect.top() + inner_rect.height() * 0.48)
            sheen.setColorAt(0.0, QColor(220, 255, 240, 44))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(sheen)
            p.drawRect(QRectF(inner_rect.left(), inner_rect.top(), inner_rect.width(), inner_rect.height() * 0.48))
            p.restore()
        else:
            # Clearly dimmed dark state when OFF
            bevel = QLinearGradient(0, rect.top(), 0, rect.bottom())
            bevel.setColorAt(0.0, QColor("#4A4E58"))
            bevel.setColorAt(1.0, QColor("#27292F"))
            p.setPen(QPen(bevel, 1.3))
            p.setBrush(QColor(15, 16, 19, 185))
            p.drawPath(outer_path)

            core = QLinearGradient(0, inner_rect.top(), 0, inner_rect.bottom())
            core.setColorAt(0.0, QColor(36, 38, 44, 150 if self._hovered else 125))
            core.setColorAt(1.0, QColor(18, 19, 23, 175))
            p.setPen(QPen(QColor(255, 255, 255, 22), 0.9))
            p.setBrush(core)
            p.drawPath(inner_path)

        # Centered [Power Icon] + [ON / OFF] row
        label_text = "ON" if checked else "OFF"
        title_font = QFont("Segoe UI", 16, QFont.Bold)
        fm = QFontMetrics(title_font)
        text_w = fm.horizontalAdvance(label_text)
        icon_r = 7.2
        gap = 8.0
        total_w = (icon_r * 2.0) + gap + text_w
        start_x = inner_rect.center().x() - total_w * 0.5
        row_cy = inner_rect.top() + inner_rect.height() * 0.37

        icon_col = QColor("#5AF2B4") if checked else QColor("#7B818E")
        self._draw_power_icon(p, start_x + icon_r, row_cy, icon_r, icon_col)

        p.setFont(title_font)
        text_rect = QRectF(start_x + icon_r * 2.0 + gap, row_cy - 13.0, text_w + 6.0, 26.0)
        p.setPen(QColor(0, 0, 0, 145))
        p.drawText(text_rect.translated(0, 1.2), Qt.AlignVCenter | Qt.AlignLeft, label_text)
        p.setPen(QColor("#FFFFFF") if checked else QColor("#989FA9"))
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, label_text)

        # Clean subtitle
        sub_font = QFont("Segoe UI")
        sub_font.setPointSizeF(8.0)
        p.setFont(sub_font)
        p.setPen(QColor("#BEE2D2") if checked else QColor("#757B87"))
        p.drawText(
            QRectF(inner_rect.left() + 6, inner_rect.top() + inner_rect.height() * 0.58, inner_rect.width() - 12, 18.0),
            Qt.AlignCenter,
            "Screen Sync Active  •  Click to turn off" if checked else "Screen Sync Paused  •  Click to turn on",
        )


# =============================================================================
# 3D Tactile Extruded Region Pill Button
# =============================================================================
class RegionPillButton(QAbstractButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(34)
        self._hovered = False

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(QFont("Segoe UI", 9))
        return QSize(max(104, fm.horizontalAdvance(self.text()) + 44), 34)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        down = self.isDown()
        dy = 1.4 if down else 0.0
        rect = QRectF(1.5, 1.2 + dy, self.width() - 3.0, self.height() - 5.0)
        rad = rect.height() * 0.5
        checked = self.isChecked()

        if not down:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 155))
            p.drawRoundedRect(rect.translated(0, 2.6), rad, rad)
            if checked:
                p.setBrush(QColor(224, 146, 27, 36))
                p.drawRoundedRect(rect.adjusted(-1.2, -0.5, 1.2, 2.2), rad + 1.0, rad + 1.0)

        if checked:
            fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
            fill.setColorAt(0.0, QColor("#3A2C19"))
            fill.setColorAt(0.55, QColor("#271E12"))
            fill.setColorAt(1.0, QColor("#1B140C"))
            border = QLinearGradient(0, rect.top(), 0, rect.bottom())
            border.setColorAt(0.0, QColor("#FAD182"))
            border.setColorAt(1.0, QColor("#A66714"))
            p.setPen(QPen(border, 1.45))
            p.setBrush(fill)
        else:
            fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
            fill.setColorAt(0.0, QColor("#292B32" if self._hovered else "#23252B"))
            fill.setColorAt(0.55, QColor("#1C1D22" if self._hovered else "#18191E"))
            fill.setColorAt(1.0, QColor("#131418"))
            border = QLinearGradient(0, rect.top(), 0, rect.bottom())
            border.setColorAt(0.0, QColor("#4A4E59" if self._hovered else "#383B44"))
            border.setColorAt(1.0, QColor("#1C1D22"))
            p.setPen(QPen(border, 1.1))
            p.setBrush(fill)
        p.drawRoundedRect(rect, rad, rad)

        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), rad - 1.0, rad - 1.0)
        p.setClipPath(clip)
        top_shine = QLinearGradient(0, rect.top(), 0, rect.top() + rect.height() * 0.45)
        top_shine.setColorAt(0.0, QColor(255, 255, 255, 34 if checked else 22))
        top_shine.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(top_shine)
        p.drawRect(QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.45))
        p.restore()

        ix = 12.5
        iy = rect.center().y()
        if checked:
            p.setPen(QPen(QColor("#F3B44B"), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(ix + 5, iy), 5.2, 5.2)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#FFE094"))
            p.drawEllipse(QPointF(ix + 5, iy), 2.5, 2.5)
        else:
            p.setPen(QPen(QColor("#787D8A"), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(ix + 1, iy - 4.4, 8.8, 8.8), 2.0, 2.0)

        p.setFont(QFont("Segoe UI", 9, QFont.Medium if checked else QFont.Normal))
        p.setPen(QColor("#FAF3E6") if checked else QColor("#C0C4CE"))
        p.drawText(rect.adjusted(28, 0, -10, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())


# =============================================================================
# 3D Tactile Machined Push Button
# =============================================================================
class Tactile3DButton(QAbstractButton):
    def __init__(self, text: str, accent: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self._accent = accent
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(36)

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        down = self.isDown()
        dy = 1.4 if down else 0.0
        rect = QRectF(1.5, 1.2 + dy, self.width() - 3.0, self.height() - 5.0)
        rad = 8.0

        if not down:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(rect.translated(0, 2.6), rad, rad)

        if self._accent:
            fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
            fill.setColorAt(0.0, QColor("#402E18" if self._hovered else "#352614"))
            fill.setColorAt(1.0, QColor("#1E160C"))
            border = QLinearGradient(0, rect.top(), 0, rect.bottom())
            border.setColorAt(0.0, QColor("#FAD182"))
            border.setColorAt(1.0, QColor("#9C6014"))
            txt_col = QColor("#FCE0A2")
        else:
            fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
            fill.setColorAt(0.0, QColor("#2D3038" if self._hovered else "#25272E"))
            fill.setColorAt(1.0, QColor("#15161B"))
            border = QLinearGradient(0, rect.top(), 0, rect.bottom())
            border.setColorAt(0.0, QColor("#4D525E" if self._hovered else "#3A3D47"))
            border.setColorAt(1.0, QColor("#1B1C21"))
            txt_col = QColor("#EEF0F6")

        p.setPen(QPen(border, 1.2))
        p.setBrush(fill)
        p.drawRoundedRect(rect, rad, rad)

        p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
        p.drawLine(QPointF(rect.left() + 8, rect.top() + 1.2), QPointF(rect.right() - 8, rect.top() + 1.2))

        p.setFont(QFont("Segoe UI", 9, QFont.DemiBold))
        p.setPen(txt_col)
        p.drawText(rect, Qt.AlignCenter, self.text())


# =============================================================================
# 3D Glossy 24-Segment Glowing LED Bar
# =============================================================================
class SegmentedLedBar(QWidget):
    def __init__(self, segments: int = 24, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments = segments
        self._rgb = (224, 146, 27)
        self._active = True
        self.setFixedHeight(22)

    def set_color(self, r: int, g: int, b: int, active: bool = True) -> None:
        if (r, g, b) != self._rgb or active != self._active:
            self._rgb = (r, g, b)
            self._active = active
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = float(self.width())
        h = float(self.height())
        gap = 3.2
        seg_w = max(4.0, (w - gap * (self._segments - 1)) / self._segments)
        r, g, b = boost_preview_rgb(*self._rgb, min_val=0.50) if self._active else (42, 44, 48)

        if self._active:
            bloom = QLinearGradient(0, 0, 0, h)
            bloom.setColorAt(0.0, QColor(r, g, b, 12))
            bloom.setColorAt(0.5, QColor(r, g, b, 68))
            bloom.setColorAt(1.0, QColor(r, g, b, 12))
            p.setPen(Qt.NoPen)
            p.setBrush(bloom)
            p.drawRoundedRect(QRectF(0, 1, w, h - 2), 5.0, 5.0)

        p.setPen(Qt.NoPen)
        for i in range(self._segments):
            x = i * (seg_w + gap)
            rect = QRectF(x, 4.5, seg_w, h - 9.0)
            if self._active:
                ef = 0.85 + 0.15 * (1.0 - abs((i / max(1, self._segments - 1)) * 2.0 - 1.0))
                top_c = QColor(min(255, int(r * ef + 38)), min(255, int(g * ef + 38)), min(255, int(b * ef + 38)))
                bot_c = QColor(int(r * ef * 0.72), int(g * ef * 0.72), int(b * ef * 0.72))
                g_seg = QLinearGradient(0, rect.top(), 0, rect.bottom())
                g_seg.setColorAt(0.0, top_c)
                g_seg.setColorAt(1.0, bot_c)
                p.setBrush(g_seg)
            else:
                p.setBrush(QColor("#232428"))
            p.drawRoundedRect(rect, 2.2, 2.2)


# =============================================================================
# Custom 3D Painted Amber Slider
# =============================================================================
class Amber3DSlider(QWidget):
    valueChanged = Signal(int)

    def __init__(self, min_val: int, max_val: int, value: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._min = min_val
        self._max = max_val
        self._val = max(min_val, min(max_val, value))
        self._dragging = False
        self._hovered = False
        self.setFixedHeight(20)
        self.setCursor(Qt.PointingHandCursor)

    def value(self) -> int:
        return self._val

    def setValue(self, val: int) -> None:
        clamped = max(self._min, min(self._max, int(val)))
        if clamped != self._val:
            self._val = clamped
            self.update()
            self.valueChanged.emit(clamped)

    def _val_from_x(self, x: float) -> int:
        pad = 9.0
        span = max(1.0, self.width() - pad * 2.0)
        frac = max(0.0, min(1.0, (x - pad) / span))
        return int(round(self._min + frac * (self._max - self._min)))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._dragging = True
            self.setValue(self._val_from_x(event.position().x()))
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._dragging:
            self.setValue(self._val_from_x(event.position().x()))
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._dragging = False
        event.accept()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        pad = 9.0
        cy = self.height() * 0.5
        track_w = max(1.0, self.width() - pad * 2.0)
        frac = (self._val - self._min) / max(1.0, float(self._max - self._min))
        kx = pad + frac * track_w

        groove = QRectF(pad, cy - 2.4, track_w, 4.8)
        p.setPen(QPen(QColor("#2A2B30"), 0.8))
        p.setBrush(QColor("#0B0B0D"))
        p.drawRoundedRect(groove, 2.4, 2.4)

        if kx > pad + 1.0:
            fill_rect = QRectF(pad, cy - 2.4, kx - pad, 4.8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(235, 162, 48, 38))
            p.drawRoundedRect(fill_rect.adjusted(0, -2.2, 0, 2.2), 4.2, 4.2)

            grad = QLinearGradient(pad, 0, kx, 0)
            grad.setColorAt(0.0, QColor("#9C6014"))
            grad.setColorAt(0.7, QColor("#E49D2E"))
            grad.setColorAt(1.0, QColor("#F8C96E"))
            p.setBrush(grad)
            p.drawRoundedRect(fill_rect, 2.4, 2.4)

        r = 7.0 if (self._hovered or self._dragging) else 6.4
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawEllipse(QPointF(kx, cy + 2.0), r + 0.8, r + 0.8)
        p.setBrush(QColor(240, 170, 56, 55))
        p.drawEllipse(QPointF(kx, cy), r + 2.0, r + 2.0)

        sphere = QRadialGradient(kx - r * 0.32, cy - r * 0.35, r * 1.45)
        sphere.setColorAt(0.0, QColor("#FFF4D4"))
        sphere.setColorAt(0.45, QColor("#F3BA5B"))
        sphere.setColorAt(0.85, QColor("#BE7A1C"))
        sphere.setColorAt(1.0, QColor("#7E4D0E"))
        p.setPen(QPen(QColor("#FCE2A6"), 0.8))
        p.setBrush(sphere)
        p.drawEllipse(QPointF(kx, cy), r, r)


# =============================================================================
# Custom 3D Painted Radio Button
# =============================================================================
class AmberRadioButton(QAbstractButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(22)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(QFont("Segoe UI", 9))
        return QSize(fm.horizontalAdvance(self.text()) + 24, 22)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy = self.height() * 0.5
        cx = 8.5
        checked = self.isChecked()

        if checked:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(229, 156, 42, 42))
            p.drawEllipse(QPointF(cx, cy), 8.2, 8.2)
            p.setPen(QPen(QColor("#E8A438"), 1.5))
            p.setBrush(QColor("#1A1610"))
            p.drawEllipse(QPointF(cx, cy), 6.0, 6.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#F7C266"))
            p.drawEllipse(QPointF(cx, cy), 3.0, 3.0)
        else:
            p.setPen(QPen(QColor("#5C606B"), 1.4))
            p.setBrush(QColor("#111214"))
            p.drawEllipse(QPointF(cx, cy), 6.0, 6.0)

        p.setFont(QFont("Segoe UI", 9))
        p.setPen(QColor("#E6EAF2") if checked else QColor("#A5AAB6"))
        p.drawText(QRectF(21, 0, self.width() - 21, self.height()), Qt.AlignVCenter | Qt.AlignLeft, self.text())


# =============================================================================
# 3D Pill Toggle Switch
# =============================================================================
class AmberToggleSwitch(QAbstractButton):
    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(46, 24)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob_pos", self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def _get_pos(self) -> float:
        return self._pos

    def _set_pos(self, val: float) -> None:
        self._pos = val
        self.update()

    knob_pos = Property(float, _get_pos, _set_pos)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(1.5, 1.5, self.width() - 3.0, self.height() - 3.0)
        rad = rect.height() * 0.5

        if self._pos > 0.5:
            grad = QLinearGradient(rect.left(), rect.top(), rect.right(), rect.bottom())
            grad.setColorAt(0.0, QColor("#7E561C"))
            grad.setColorAt(0.6, QColor("#C68B2E"))
            grad.setColorAt(1.0, QColor("#E4AC4B"))
            p.setBrush(grad)
            p.setPen(QPen(QColor("#E9BA66"), 0.9))
        else:
            p.setBrush(QColor("#1E1F24"))
            p.setPen(QPen(QColor("#35373F"), 0.9))
        p.drawRoundedRect(rect, rad, rad)

        knob_d = rect.height() - 4.5
        kx = rect.left() + 2.25 + self._pos * (rect.width() - knob_d - 4.5)
        ky = rect.top() + 2.25

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 125))
        p.drawEllipse(QRectF(kx, ky + 1.2, knob_d, knob_d))

        thumb = QRadialGradient(kx + knob_d * 0.35, ky + knob_d * 0.32, knob_d * 0.85)
        thumb.setColorAt(0.0, QColor("#FFFFFF"))
        thumb.setColorAt(0.7, QColor("#EAECEF"))
        thumb.setColorAt(1.0, QColor("#C5C9D2"))
        p.setBrush(thumb)
        p.drawEllipse(QRectF(kx, ky, knob_d, knob_d))


# =============================================================================
# Dynamic System Tray Icon (AmbientSync AS Logo + Live RGB Status Dot)
# =============================================================================
_CACHED_TRAY_LOGO: Optional[QPixmap] = None


def build_tray_pixmap(r: int, g: int, b: int, active: bool = True) -> QPixmap:
    global _CACHED_TRAY_LOGO
    if _CACHED_TRAY_LOGO is None:
        p_logo = get_asset_path("ambientsync_logo.png")
        if os.path.exists(p_logo):
            _CACHED_TRAY_LOGO = QPixmap(p_logo)

    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)

    pr, pg, pb = boost_preview_rgb(r, g, b, min_val=0.58) if active else (95, 100, 110)

    if _CACHED_TRAY_LOGO is not None and not _CACHED_TRAY_LOGO.isNull():
        p.drawPixmap(QRectF(2, 2, 60, 60).toRect(), _CACHED_TRAY_LOGO)
        # Live RGB status badge dot in bottom-right corner
        p.setPen(QPen(QColor("#0B0D14"), 3.0))
        p.setBrush(QColor(pr, pg, pb))
        p.drawEllipse(QPointF(50, 50), 10.5, 10.5)
    else:
        fill = QColor(pr, pg, pb)
        p.setPen(QPen(QColor("#0C0C0E"), 4))
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(6, 6, 52, 52), 14, 14)
    p.end()
    return pm


# =============================================================================
# Compact 3D Clickable Static Color Swatch Chip (For Paused-State Backlight)
# =============================================================================
class ColorSwatchButton(QAbstractButton):
    def __init__(self, hex_color: str = "#E0921B", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hex = hex_color.upper()
        self._color = QColor(self._hex)
        self._dimmed = False
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(102, 26)

    def set_swatch_color(self, hex_color: str, dimmed: bool = False) -> None:
        self._hex = hex_color.upper()
        self._color = QColor(self._hex)
        self._dimmed = dimmed
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        dy = 1.0 if self.isDown() else 0.0
        rect = QRectF(1.0, 1.0 + dy, self.width() - 2.0, self.height() - 3.0)
        rad = 6.5

        if not self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 130))
            p.drawRoundedRect(rect.translated(0, 1.8), rad, rad)

        bg = QLinearGradient(0, rect.top(), 0, rect.bottom())
        bg.setColorAt(0.0, QColor("#292B32" if self._hovered else "#212329"))
        bg.setColorAt(1.0, QColor("#141519"))
        p.setPen(QPen(QColor("#525663" if self._hovered else "#333640"), 1.0))
        p.setBrush(bg)
        p.drawRoundedRect(rect, rad, rad)

        # Color preview dot
        dot = QRectF(rect.left() + 7.0, rect.center().y() - 6.0, 12.0, 12.0)
        c = QColor("#2C2E36") if self._dimmed else self._color
        p.setPen(QPen(QColor(255, 255, 255, 70 if not self._dimmed else 25), 0.9))
        p.setBrush(c)
        p.drawRoundedRect(dot, 3.0, 3.0)

        p.setFont(QFont("Segoe UI", 8, QFont.DemiBold))
        p.setPen(QColor("#787E8C") if self._dimmed else QColor("#DCE0EA"))
        p.drawText(rect.adjusted(24, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, self._hex)
