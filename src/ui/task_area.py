"""任务树区域：滚动树、选中/悬停、详情面板、子任务操作。

从 FloatingWidget 拆出，独立管理树相关状态与几何同步。
对外协作：state_changed（请求存档+刷新）、subtask_claimed（完成领奖通知）。
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QRect, QTimer, Signal
from PySide6.QtGui import QCursor, QHelpEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QSpinBox,
    QStyle,
    QStyleOptionSlider,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..currency_display import CurrencyDisplay
from ..task_actions import (
    try_complete_task,
    try_complete_subtask_group,
    try_delete_task,
)
from ..models import AppState, Subtask, Task, TaskStatus
from ..storage import save_state
from ..task_manager import TaskManager
from .confirm import ask_yes_no
from .task_shared import (
    completion_bonus_gold,
    task_detail_actions_signature,
    make_empty_subtasks_hint,
    make_task_block,
    make_task_root_row,
    make_tree_node_row,
    prompt_decompose_titles,
    subtree_has_unclaimed,
    visible_subtask_structure,
    wrap_indented_subtask_row,
)
from .odometer import RollingAmount
from .qt import (
    clear_layout,
    drain_layout_widgets,
    make_section_title,
    pin_html_label_width,
    set_label_html,
    set_label_text,
)
from .task_tree import (
    SubtaskActionCallbacks,
    TreeRow,
    append_subtask_detail_actions,
    apply_task_block_hover,
    apply_task_block_ui,
    apply_subtask_block_ui,
)
from ..text import (
    format_task_ops_html,
    format_task_root_line_html,
    format_subtasks_focus_hint_html,
    format_tree_detail_html,
    format_tree_node_html,
)


class TaskTreeArea(QWidget):
    """任务树：顶层任务列表 + 子任务目录 + 详情面板 + 子任务操作。"""

    state_changed = Signal()
    subtask_claimed = Signal(str, object)  # (title, Reward)
    task_completed = Signal()

    def __init__(
        self,
        state: AppState,
        manager: TaskManager,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.state = state
        self.manager = manager

        self._subtask_structure_sig: tuple | None = None
        self._subtask_line_labels: dict[str, QLabel] = {}
        self._tree_row_widgets: dict[str, TreeRow] = {}
        self._subtask_blocks: dict[str, QWidget] = {}
        self._task_root_rows: dict[str, TreeRow] = {}
        self._task_root_lines: dict[str, QLabel] = {}
        self._task_blocks: dict[str, QWidget] = {}
        self._expanded_task_ids: set[str] = set()
        self._sub_add_parent_id: Optional[str] = None
        self._selected_task_id: str = ""
        self._selected_subtask_id: str = ""
        self._task_detail_actions_sig: tuple | None = None
        self._hovered_task_id: str = ""
        self._state_sync_pending = False
        self._local_refresh_pending = False
        self._geometry_sync_pending = False
        self._geometry_syncing = False
        self._detail_currency = CurrencyDisplay(0.0, 0.0)
        self._detail_focus_key = ""
        # 折叠/展开时的滚动锚定：记录被点行的视口内纵坐标，重建后恢复
        self._tree_scroll_anchor: Optional[tuple[str, int]] = None

        self._build_ui()
        self.refresh()

    # ---------- UI ----------
    def _build_ui(self) -> None:
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # 任务树（父任务 + 子任务目录）
        self.task_tree_section = QWidget()
        self.task_tree_section.setObjectName("TaskTreeSection")
        self.task_tree_section.setSizePolicy(
            QSizePolicy.Preferred,
            QSizePolicy.Expanding,
        )
        tree_lay = QVBoxLayout(self.task_tree_section)
        tree_lay.setContentsMargins(0, 0, 0, 0)
        tree_lay.setSpacing(6)
        tree_lay.addWidget(make_section_title("任务"))

        self.subtasks_scroll = QScrollArea()
        self.subtasks_scroll.setObjectName("SubtaskScroll")
        self.subtasks_scroll.setFrameShape(QFrame.NoFrame)
        self.subtasks_scroll.setWidgetResizable(False)
        # 最小高度保持在窗口 600 预算内，避免固定部分(顶栏+全局+按钮)把窗口顶高
        self.subtasks_scroll.setMinimumHeight(160)
        self.subtasks_scroll.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Expanding,
        )
        self.subtasks_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.subtasks_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.subtasks_container = QWidget()
        self.subtasks_container.setObjectName("SubtaskContainer")
        self.subtasks_container.setAutoFillBackground(True)
        self.subtasks_scroll.viewport().setObjectName("SubtaskViewport")
        self.subtasks_scroll.viewport().setAutoFillBackground(True)
        self.subtasks_layout = QVBoxLayout(self.subtasks_container)
        self.subtasks_layout.setContentsMargins(0, 0, 0, 0)
        self.subtasks_layout.setSpacing(2)
        self.subtasks_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)

        self.subtasks_hbar = QScrollBar(Qt.Orientation.Horizontal)
        self.subtasks_hbar.setObjectName("SubtaskHBar")
        self.subtasks_hbar.setCursor(Qt.PointingHandCursor)
        self.subtasks_hbar.setAttribute(Qt.WA_Hover, True)
        self.subtasks_hbar.setAutoFillBackground(True)
        self.subtasks_hbar.installEventFilter(self)
        self.subtasks_hbar.hide()
        self.subtasks_vbar = self.subtasks_scroll.verticalScrollBar()
        self.subtasks_vbar.setAttribute(Qt.WA_Hover, True)
        self.subtasks_vbar.setAutoFillBackground(True)
        self.subtasks_vbar.installEventFilter(self)
        inner_hbar = self.subtasks_scroll.horizontalScrollBar()
        inner_hbar.rangeChanged.connect(self._sync_subtasks_hbar)
        inner_hbar.valueChanged.connect(self._on_subtasks_inner_hscroll)
        self.subtasks_hbar.valueChanged.connect(self._on_subtasks_outer_hscroll)

        self.subtasks_scroll.viewport().installEventFilter(self)
        self.subtasks_scroll.setWidget(self.subtasks_container)
        tree_lay.addWidget(self.subtasks_scroll, 1)
        tree_lay.addWidget(self.subtasks_hbar)

        self.subtasks_hint = QLabel("")
        self.subtasks_hint.setObjectName("SubtaskHint")
        self.subtasks_hint.setWordWrap(True)
        self.subtasks_hint.hide()
        tree_lay.addWidget(self.subtasks_hint)

        self.subtasks_empty = QLabel("还没有任务")
        self.subtasks_empty.setObjectName("SubtaskList")
        self.subtasks_empty.setWordWrap(True)
        tree_lay.addWidget(self.subtasks_empty)

        self.subtask_actions = QWidget()
        self.subtask_actions.setObjectName("SubtaskActions")
        self.subtask_actions.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        actions_layout = QVBoxLayout(self.subtask_actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(4)

        self.subtask_add_title = make_section_title("添加子任务")
        self.subtask_add_title.setWordWrap(False)
        actions_layout.addWidget(self.subtask_add_title)

        add_sub_row = QHBoxLayout()
        add_sub_row.setSpacing(4)
        self.subtask_input = QLineEdit()
        self.subtask_input.setObjectName("SubtaskInput")
        self.subtask_input.setPlaceholderText("子任务标题…")
        self.subtask_input.returnPressed.connect(self._on_add_subtask)
        add_sub_row.addWidget(self.subtask_input, 1)
        default_min = max(
            1, int(self.state.settings.get("subtask_default_target_minutes", 10)),
        )
        self.subtask_min_spin = QSpinBox()
        self.subtask_min_spin.setObjectName("SubtaskMinSpin")
        self.subtask_min_spin.setRange(1, 999)
        self.subtask_min_spin.setValue(default_min)
        self.subtask_min_spin.setPrefix("最少 ")
        self.subtask_min_spin.setSuffix(" 分")
        self.subtask_min_spin.setToolTip("新任务需运行的最短时间（达标后可完成领奖）")
        self.subtask_min_spin.setFixedWidth(96)
        self.subtask_min_spin.valueChanged.connect(self._on_subtask_min_changed)
        add_sub_row.addWidget(self.subtask_min_spin)
        self.sub_add_btn = QPushButton("添加")
        self.sub_add_btn.setObjectName("SubAddBtn")
        self.sub_add_btn.setCursor(Qt.PointingHandCursor)
        self.sub_add_btn.clicked.connect(self._on_add_subtask)
        add_sub_row.addWidget(self.sub_add_btn)
        self.add_sub_row = QWidget()
        self.add_sub_row.setLayout(add_sub_row)
        actions_layout.addWidget(self.add_sub_row)

        self.task_detail_panel = QWidget()
        self.task_detail_panel.setObjectName("TaskDetailPanel")
        # 面板内容随选中变化；忽略其垂直尺寸贡献，让外层布局分配面板高度，
        # 否则点击任务树后详情面板的最小高度会把整个悬浮窗顶高
        self.task_detail_panel.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        detail_lay = QVBoxLayout(self.task_detail_panel)
        detail_lay.setContentsMargins(8, 6, 8, 6)
        detail_lay.setSpacing(4)

        self.task_detail_title = QLabel("")
        self.task_detail_title.setObjectName("TaskDetailTitle")
        self.task_detail_title.setWordWrap(True)
        detail_lay.addWidget(self.task_detail_title)

        currency_row = QHBoxLayout()
        currency_row.setContentsMargins(0, 0, 0, 0)
        currency_row.setSpacing(6)
        self.task_detail_ops = QLabel("")
        self.task_detail_ops.setObjectName("TaskDetailStats")
        self.task_detail_ops.setTextFormat(Qt.RichText)
        gold_cap = QLabel("金")
        gold_cap.setObjectName("GlobalCap")
        gold_cap.setStyleSheet("color: #f5c842; font-weight: 700; font-size: 13px;")
        self.detail_gold_reel = RollingAmount("#f5c842")
        diam_cap = QLabel("钻")
        diam_cap.setObjectName("GlobalCap")
        diam_cap.setStyleSheet("color: #5ec8f2; font-weight: 700; font-size: 13px;")
        self.detail_diamond_reel = RollingAmount("#5ec8f2")
        currency_row.addWidget(self.task_detail_ops)
        currency_row.addWidget(gold_cap)
        currency_row.addWidget(self.detail_gold_reel)
        currency_row.addWidget(diam_cap)
        currency_row.addWidget(self.detail_diamond_reel)
        currency_row.addStretch(1)
        self.task_detail_currency_row = QWidget()
        self.task_detail_currency_row.setLayout(currency_row)
        detail_lay.addWidget(self.task_detail_currency_row)

        self.task_detail_stats = QLabel("")
        self.task_detail_stats.setObjectName("TaskDetailStats")
        self.task_detail_stats.setWordWrap(True)
        self.task_detail_stats.setTextFormat(Qt.RichText)
        detail_lay.addWidget(self.task_detail_stats)

        self.task_detail_btn_row = QWidget()
        self.task_detail_btn_row.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.task_detail_btn_lay = QHBoxLayout(self.task_detail_btn_row)
        self.task_detail_btn_lay.setContentsMargins(0, 0, 0, 0)
        self.task_detail_btn_lay.setSpacing(6)
        detail_lay.addWidget(self.task_detail_btn_row)

        self.task_detail_panel.hide()

        v.addWidget(self.task_tree_section, 1)

        self.subtask_actions.hide()
        v.addWidget(self.subtask_actions)
        v.addWidget(self.task_detail_panel)

        self.task_add_btn = QPushButton("新建顶层任务")
        self.task_add_btn.setObjectName("TaskAddBtn")
        self.task_add_btn.setCursor(Qt.PointingHandCursor)
        self.task_add_btn.setToolTip("创建与当前列表并列的新任务（非子任务）")
        self.task_add_btn.clicked.connect(self._on_add_task)
        v.addWidget(self.task_add_btn)

    def refresh(
        self,
        *,
        since_gold: float | None = None,
        since_diamond: float | None = None,
    ) -> None:
        """全量刷新（结构变化时）。"""
        since = self.state.since_roll
        self._apply_task_section(
            self.state.active_task(),
            since_gold=since.gold if since_gold is None else since_gold,
            since_diamond=since.diamond if since_diamond is None else since_diamond,
        )

    def refresh_stats(
        self,
        *,
        since_gold: float | None = None,
        since_diamond: float | None = None,
    ) -> None:
        """轻量刷新：只改统计文本，不重建树/按钮。"""
        since = self.state.since_roll
        self._refresh_task_ops_ui(
            since_gold=since.gold if since_gold is None else since_gold,
            since_diamond=since.diamond if since_diamond is None else since_diamond,
            allow_action_rebuild=False,
        )

    def _sync_subtasks_hbar(self, *_args) -> None:
        if not hasattr(self, "subtasks_hbar"):
            return
        inner = self.subtasks_scroll.horizontalScrollBar()
        need_hbar = (
            self.subtasks_scroll.isVisible() and inner.maximum() > 0
        )
        self.subtasks_hbar.blockSignals(True)
        self.subtasks_hbar.setRange(inner.minimum(), inner.maximum())
        self.subtasks_hbar.setPageStep(max(inner.pageStep(), 1))
        self.subtasks_hbar.setSingleStep(max(inner.singleStep(), 1))
        self.subtasks_hbar.setValue(inner.value())
        self.subtasks_hbar.blockSignals(False)
        # 仅在需要横向滚动时显示，避免显隐抖动触发视口 Resize 死循环
        if self.subtasks_hbar.isVisible() != need_hbar:
            self.subtasks_hbar.setVisible(need_hbar)
        self.subtasks_hbar.setEnabled(need_hbar)

    def _on_subtasks_inner_hscroll(self, value: int) -> None:
        if self.subtasks_hbar.value() != value:
            self.subtasks_hbar.blockSignals(True)
            self.subtasks_hbar.setValue(value)
            self.subtasks_hbar.blockSignals(False)

    def _on_subtasks_outer_hscroll(self, value: int) -> None:
        inner = self.subtasks_scroll.horizontalScrollBar()
        if inner.value() != value:
            inner.setValue(value)

    def _widget_tasks(self) -> list[Task]:
        tasks = [
            t
            for t in self.state.tasks
            if t.status in (TaskStatus.ACTIVE, TaskStatus.PAUSED)
        ]
        return sorted(tasks, key=lambda t: float(t.created_at or 0), reverse=True)

    @staticmethod
    def _sub_line_key(task_id: str, sub_id: str) -> str:
        return f"{task_id}:{sub_id}"

    def _sync_expanded_tasks(self, active: Task | None) -> None:
        valid = {t.id for t in self._widget_tasks()}
        self._expanded_task_ids &= valid

    def _is_task_expanded(self, task_id: str) -> bool:
        return task_id in self._expanded_task_ids

    def _reveal_subtask_path(self, task_id: str, subtask_id: str) -> None:
        """展开顶层任务并展开到子项的路径（不全树展开）。"""
        self._expanded_task_ids.add(task_id)
        self.manager.expand_subtask_path(task_id, subtask_id)

    def _request_state_sync(self) -> None:
        """延迟到点击处理结束后再存档+刷新，避免销毁当前按钮导致卡死。"""
        self._task_detail_actions_sig = None
        if self._state_sync_pending:
            return
        self._state_sync_pending = True
        QTimer.singleShot(0, self._flush_state_sync)

    def _flush_state_sync(self) -> None:
        self._state_sync_pending = False
        self.state_changed.emit()

    def _request_local_refresh(self) -> None:
        """仅刷新悬浮窗，不写盘。"""
        if self._local_refresh_pending:
            return
        self._local_refresh_pending = True
        QTimer.singleShot(0, self._flush_local_refresh)

    def _flush_local_refresh(self) -> None:
        self._local_refresh_pending = False
        self.refresh()

    def _measure_subtasks_content_size(self) -> tuple[int, int]:
        """按子控件 sizeHint 累加，避免布局未激活时 minimumSize 变成 1px 把树裁没。"""
        self.subtasks_layout.activate()
        spacing = max(self.subtasks_layout.spacing(), 0)
        total_w = 1
        total_h = 0
        counted = 0
        for i in range(self.subtasks_layout.count()):
            item = self.subtasks_layout.itemAt(i)
            if item is None:
                continue
            widget = item.widget()
            if widget is None or not widget.isVisible():
                continue
            hint = widget.minimumSizeHint()
            if hint.width() <= 0 or hint.height() <= 0:
                hint = widget.sizeHint()
            total_w = max(
                total_w,
                hint.width(),
                widget.minimumWidth(),
                1,
            )
            total_h += max(hint.height(), 22)
            counted += 1
        if counted:
            total_h += spacing * max(0, counted - 1)
        else:
            total_h = 1
        row_floor = 22 * max(len(self._task_blocks) + len(self._tree_row_widgets), 0)
        return total_w, max(total_h, row_floor, 1)

    def _request_geometry_sync(self) -> None:
        """延迟几何同步，避免 Resize 事件重入卡死。"""
        if self._geometry_sync_pending:
            return
        self._geometry_sync_pending = True
        QTimer.singleShot(0, self._flush_geometry_sync)

    def _flush_geometry_sync(self) -> None:
        self._geometry_sync_pending = False
        self._sync_subtasks_container_geometry()

    def _sync_subtasks_container_geometry(self) -> None:
        """按内容实际宽度撑开容器，超出时出现横向/纵向滚动条。"""
        if self._geometry_syncing:
            return
        if not self.subtasks_scroll.isVisible():
            self.subtasks_hbar.hide()
            return
        self._geometry_syncing = True
        try:
            content_w, content_h = self._measure_subtasks_content_size()
            viewport = self.subtasks_scroll.viewport()
            vw = max(viewport.width(), 1)
            w = max(content_w, vw)
            h = max(content_h, 1)
            if (
                self.subtasks_container.width() != w
                or self.subtasks_container.height() != h
            ):
                self.subtasks_container.resize(w, h)
            self._sync_subtasks_hbar()
        finally:
            self._geometry_syncing = False

    def _task_id_for_widget(self, widget: QWidget) -> str:
        for task_id, block in self._task_blocks.items():
            if widget is block or block.isAncestorOf(widget):
                return task_id
        return ""

    def _apply_task_hover_ui(self) -> None:
        for task_id, block in self._task_blocks.items():
            apply_task_block_hover(
                block,
                hovered=task_id == self._hovered_task_id,
            )

    def _sync_task_block_hover(self) -> None:
        pos = QCursor.pos()
        hovered_id = ""
        for task_id, block in self._task_blocks.items():
            if not block.isVisible():
                continue
            if block.rect().contains(block.mapFromGlobal(pos)):
                hovered_id = task_id
                break
        if hovered_id != self._hovered_task_id:
            self._hovered_task_id = hovered_id
            self._apply_task_hover_ui()

    def _install_task_hover_filters(self, block: QWidget) -> None:
        # 只装在 TaskBlock 上，不要递归装到每个子控件（否则悬停事件风暴会卡死）
        block.setAttribute(Qt.WA_Hover, True)
        block.installEventFilter(self)

    @staticmethod
    def _scrollbar_handle_rect(bar: QScrollBar) -> QRect:
        opt = QStyleOptionSlider()
        bar.initStyleOption(opt)
        return bar.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar,
            opt,
            QStyle.SubControl.SC_ScrollBarSlider,
            bar,
        )

    def _scrollbar_handle_tooltip(self, bar: QScrollBar) -> str:
        if bar is self.subtasks_hbar:
            return "左右拖动查看完整标题"
        return "上下滚动任务列表"

    def _show_scrollbar_handle_tooltip(self, bar: QScrollBar, event: QHelpEvent) -> bool:
        if not bar.isEnabled():
            QToolTip.hideText()
            return True
        handle = self._scrollbar_handle_rect(bar)
        if handle.contains(event.position().toPoint()):
            QToolTip.showText(
                event.globalPosition().toPoint(),
                self._scrollbar_handle_tooltip(bar),
                bar,
                handle,
            )
            return True
        QToolTip.hideText()
        return True

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if isinstance(obj, QWidget):
            task_id = self._task_id_for_widget(obj)
            if task_id:
                if event.type() in (
                    QEvent.Type.Enter,
                    QEvent.Type.HoverEnter,
                ):
                    if self._hovered_task_id != task_id:
                        self._hovered_task_id = task_id
                        self._apply_task_hover_ui()
                elif event.type() in (
                    QEvent.Type.Leave,
                    QEvent.Type.HoverLeave,
                ):
                    QTimer.singleShot(0, self._sync_task_block_hover)
        hbar = getattr(self, "subtasks_hbar", None)
        vbar = getattr(self, "subtasks_vbar", None)
        if hbar is not None and vbar is not None and obj in (hbar, vbar):
            if event.type() == QEvent.Type.ToolTip:
                if isinstance(event, QHelpEvent):
                    return self._show_scrollbar_handle_tooltip(obj, event)
            elif event.type() == QEvent.Type.Leave:
                QToolTip.hideText()
        if (
            obj is self.subtasks_scroll.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            self._request_geometry_sync()
        return super().eventFilter(obj, event)

    def _apply_tree_selection_chrome(self) -> None:
        """选中/聚焦描边（不更新文本，开销低）。"""
        for task_id, row in self._task_root_rows.items():
            row.set_row_selected(
                task_id == self._selected_task_id and not self._selected_subtask_id
            )
        for key, row in self._tree_row_widgets.items():
            task_id, sub_id = key.split(":", 1)
            row.set_row_selected(
                task_id == self._selected_task_id
                and sub_id == self._selected_subtask_id
            )
            task = self.manager.get(task_id)
            active_path: frozenset[str] = frozenset()
            if task is not None and task.status == TaskStatus.ACTIVE:
                active_path = task.active_focus_path_ids()
            in_path = sub_id in active_path
            row.set_row_focused(in_path)

        for key, sub_block in self._subtask_blocks.items():
            task_id, sub_id = key.split(":", 1)
            task = self.manager.get(task_id)
            if task is None:
                continue
            active_path = task.active_focus_path_ids()
            is_sub_selected = (
                task_id == self._selected_task_id
                and sub_id == self._selected_subtask_id
                and bool(self._selected_subtask_id)
            )
            apply_subtask_block_ui(
                sub_block,
                selected=is_sub_selected,
                focused=sub_id in active_path,
            )

        for task in self._widget_tasks():
            block = self._task_blocks.get(task.id)
            if block is not None:
                task_selected = (
                    task.id == self._selected_task_id
                    and not self._selected_subtask_id
                )
                apply_task_block_ui(
                    block,
                    is_running=task.status == TaskStatus.ACTIVE,
                    selected=task_selected,
                    focused=bool(task.active_focus_path_ids()),
                )
                apply_task_block_hover(
                    block,
                    hovered=task.id == self._hovered_task_id,
                )

    def _refresh_tree_labels(self, *, stats_only: bool = False) -> None:
        width_changed = False
        for task in self._widget_tasks():
            editable = task.status == TaskStatus.ACTIVE
            active_path = task.active_focus_path_ids() if editable else frozenset()

            if not stats_only:
                line = self._task_root_lines.get(task.id)
                if line is not None:
                    set_label_html(
                        line,
                        format_task_root_line_html(
                            task,
                            selected=(
                                task.id == self._selected_task_id
                                and not self._selected_subtask_id
                            ),
                            is_running=task.status == TaskStatus.ACTIVE,
                            muted=task.status == TaskStatus.PAUSED,
                        ),
                    )
                    if pin_html_label_width(line):
                        width_changed = True

            for sub_key, sub_line in self._subtask_line_labels.items():
                if not sub_key.startswith(f"{task.id}:"):
                    continue
                sid = sub_key.split(":", 1)[1]
                sub = task.find_subtask(sid)
                if sub is None:
                    continue
                is_selected = (
                    task.id == self._selected_task_id
                    and sid == self._selected_subtask_id
                )
                is_current = sid in active_path
                if stats_only and not (is_selected or is_current):
                    if sub.done or "●" not in sub_line.text():
                        continue
                show_stats = is_selected or is_current
                set_label_html(
                    sub_line,
                    format_tree_node_html(
                        sub,
                        selected=is_selected,
                        is_current=is_current,
                        expanded=self.manager.is_subtask_expanded(task.id, sub.id),
                        show_stats=show_stats,
                    ),
                )
                if pin_html_label_width(sub_line):
                    width_changed = True

        if width_changed:
            self._sync_subtasks_container_geometry()

    def _detail_earned_targets(self) -> tuple[float, float]:
        task = self.manager.get(self._selected_task_id)
        if task is None:
            return 0.0, 0.0
        if not self._selected_subtask_id:
            return task.earned_totals()
        sub = task.find_subtask(self._selected_subtask_id)
        if sub is None:
            return 0.0, 0.0
        if sub.is_container():
            return sub.rollup_earned()
        return float(sub.earned_gold), float(sub.earned_diamond)

    def _paint_detail_ops_and_reels(self) -> None:
        task = self.manager.get(self._selected_task_id)
        ops = 0
        if task is not None:
            if not self._selected_subtask_id:
                ops = task.rollup_operations()
            else:
                sub = task.find_subtask(self._selected_subtask_id)
                if sub is not None:
                    ops = (
                        sub.rollup_operations()
                        if sub.is_container()
                        else sub.operations
                    )
        set_label_html(self.task_detail_ops, format_task_ops_html(ops))
        self.detail_gold_reel.set_amount(self._detail_currency.gold)
        self.detail_diamond_reel.set_amount(self._detail_currency.diamond)

    def kick_detail_currency(self) -> None:
        """开奖后追详情金/钻；换选中时由详情刷新 snap。"""
        if not self.task_detail_panel.isVisible():
            return
        gold, diamond = self._detail_earned_targets()
        self._detail_currency.step(gold, diamond, 0.0)
        self._paint_detail_ops_and_reels()

    def detail_needs_tick(self) -> bool:
        if not self.task_detail_panel.isVisible():
            return False
        gold, diamond = self._detail_earned_targets()
        return not self._detail_currency.caught_up(gold, diamond)

    def tick_detail_currency(self, dt: float) -> bool:
        if not self.task_detail_panel.isVisible():
            return False
        gold, diamond = self._detail_earned_targets()
        still = self._detail_currency.step(gold, diamond, dt)
        # 追赶时不要每 50ms 重写 ops HTML
        self.detail_gold_reel.set_amount_scrolling(self._detail_currency.gold)
        self.detail_diamond_reel.set_amount_scrolling(self._detail_currency.diamond)
        return still

    def _refresh_task_detail_stats_only(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
    ) -> None:
        if not self._selected_task_id or not self.task_detail_panel.isVisible():
            return
        task = self.manager.get(self._selected_task_id)
        if task is None:
            return
        sub: Subtask | None = None
        if self._selected_subtask_id:
            sub = task.find_subtask(self._selected_subtask_id)
        self._paint_detail_ops_and_reels()
        set_label_html(
            self.task_detail_stats,
            format_tree_detail_html(
                task,
                sub,
                since_roll_gold=since_gold,
                since_roll_diamond=since_diamond,
                completion_bonus=completion_bonus_gold(self.state),
                omit_compact_currency=True,
            ),
        )

    def _refresh_task_ops_ui(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
        allow_action_rebuild: bool = False,
    ) -> None:
        """按键/计时后仅刷新统计文本，默认不重建按钮。"""
        self._refresh_tree_labels(stats_only=not allow_action_rebuild)
        if not self._selected_task_id or not self.task_detail_panel.isVisible():
            return
        task = self.manager.get(self._selected_task_id)
        if task is None:
            return
        sub: Subtask | None = None
        if self._selected_subtask_id:
            sub = task.find_subtask(self._selected_subtask_id)
        if (
            allow_action_rebuild
            and task_detail_actions_signature(task, sub)
            != self._task_detail_actions_sig
        ):
            self._refresh_task_detail_panel(
                since_gold=since_gold,
                since_diamond=since_diamond,
            )
            return
        self._refresh_task_detail_stats_only(
            since_gold=since_gold,
            since_diamond=since_diamond,
        )

    def _on_task_toggle_fold(self, task_id: str) -> None:
        if task_id in self._expanded_task_ids:
            self._expanded_task_ids.discard(task_id)
        else:
            self._expanded_task_ids.add(task_id)
        self._remember_tree_scroll_anchor(task_id)
        self._request_local_refresh()

    def _remember_tree_scroll_anchor(self, task_id: str) -> None:
        """记录被折叠/展开行的视口内纵坐标，重建后按此恢复滚动位置。"""
        row = self._task_root_rows.get(task_id)
        if row is None:
            self._tree_scroll_anchor = None
            return
        try:
            y = row.mapTo(self.subtasks_scroll.viewport(), QPoint(0, 0)).y()
        except RuntimeError:
            self._tree_scroll_anchor = None
            return
        self._tree_scroll_anchor = (task_id, y)

    def _restore_tree_scroll_anchor(self) -> None:
        """重建后把被点行放回原视口位置（补偿滚动条值），消除列表跳动。

        两段延迟：重建期间的几何尚未落定（容器 resize 在事件队列后段），
        同步设值会被钳到 0；延后一拍后重新读取行位置再补偿。
        """
        anchor = self._tree_scroll_anchor
        if anchor is None:
            return
        self._tree_scroll_anchor = None
        task_id, vp_y = anchor
        QTimer.singleShot(0, lambda: self._apply_tree_scroll_anchor(task_id, vp_y))

    def _apply_tree_scroll_anchor(self, task_id: str, vp_y: int) -> None:
        row = self._task_root_rows.get(task_id)
        if row is None:
            return
        try:
            now_y = row.mapTo(self.subtasks_scroll.viewport(), QPoint(0, 0)).y()
        except RuntimeError:
            return
        delta = now_y - vp_y
        if delta == 0:
            return
        vbar = self.subtasks_vbar
        vbar.setValue(vbar.value() + delta)

    def _clear_tree_layout(self) -> None:
        self._task_root_rows.clear()
        self._task_root_lines.clear()
        self._subtask_blocks.clear()
        self._task_blocks.clear()
        self._hovered_task_id = ""
        self._task_detail_actions_sig = None
        drain_layout_widgets(self.subtasks_layout)

    def _refresh_task_detail_panel(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
    ) -> None:
        task_id = self._selected_task_id
        if not task_id:
            self.task_detail_panel.hide()
            self._task_detail_actions_sig = None
            return
        task = self.manager.get(task_id)
        if task is None:
            self.task_detail_panel.hide()
            self._task_detail_actions_sig = None
            return

        self.task_detail_panel.show()
        sub: Subtask | None = None
        if self._selected_subtask_id:
            sub = task.find_subtask(self._selected_subtask_id)

        title_text = sub.title if sub is not None else task.title
        set_label_text(self.task_detail_title, title_text)
        key = f"{task.id}:{self._selected_subtask_id}"
        gold, diamond = self._detail_earned_targets()
        if key != self._detail_focus_key:
            self._detail_currency.snap_to(gold, diamond)
            self._detail_focus_key = key
        else:
            self._detail_currency.step(gold, diamond, 0.0)
        self._paint_detail_ops_and_reels()
        set_label_html(
            self.task_detail_stats,
            format_tree_detail_html(
                task,
                sub,
                since_roll_gold=since_gold,
                since_roll_diamond=since_diamond,
                completion_bonus=completion_bonus_gold(self.state),
                omit_compact_currency=True,
            ),
        )

        actions_sig = task_detail_actions_signature(task, sub)
        if actions_sig == self._task_detail_actions_sig:
            return
        self._task_detail_actions_sig = actions_sig
        clear_layout(self.task_detail_btn_lay)
        if sub is None and task.status != TaskStatus.COMPLETED:
            if task.status == TaskStatus.PAUSED:
                btn = QPushButton("开始运行")
                btn.setObjectName("TaskResumeBtn")
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(
                    lambda _c=False, tid=task.id: self._on_task_resume(tid)
                )
                self.task_detail_btn_lay.addWidget(btn)
            elif task.status == TaskStatus.ACTIVE:
                btn = QPushButton("暂停")
                btn.setObjectName("TaskPauseBtn")
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(
                    lambda _c=False, tid=task.id: self._on_pause(tid)
                )
                self.task_detail_btn_lay.addWidget(btn)
                if task.subtasks and task.current_subtask() is None:
                    first_leaf = next(
                        (leaf for leaf in task.iter_leaves() if not leaf.done),
                        None,
                    )
                    if first_leaf is not None:
                        btn_start = QPushButton("开始运行")
                        btn_start.setObjectName("TaskResumeBtn")
                        btn_start.setCursor(Qt.PointingHandCursor)
                        btn_start.setToolTip("聚焦第一个未完成的子任务")
                        leaf_tid = task.id
                        leaf_sid = first_leaf.id
                        btn_start.clicked.connect(
                            lambda _c=False, tid=leaf_tid, sid=leaf_sid: (
                                self._on_sub_focus(tid, sid)
                            )
                        )
                        self.task_detail_btn_lay.addWidget(btn_start)

            complete_style = (
                "Primary" if task.status == TaskStatus.ACTIVE else "Ghost"
            )
            btn_complete = QPushButton("完成任务")
            btn_complete.setObjectName(complete_style)
            btn_complete.setCursor(Qt.PointingHandCursor)
            btn_complete.clicked.connect(
                lambda _c=False, tid=task.id: self._on_task_complete(tid)
            )
            self.task_detail_btn_lay.addWidget(btn_complete)

            btn_del = QPushButton("删除")
            btn_del.setObjectName("Danger")
            btn_del.setCursor(Qt.PointingHandCursor)
            btn_del.clicked.connect(
                lambda _c=False, tid=task.id: self._on_task_delete(tid)
            )
            self.task_detail_btn_lay.addWidget(btn_del)

        elif (
            sub is not None
            and task.status != TaskStatus.COMPLETED
        ):
            sid = sub.id
            callbacks = SubtaskActionCallbacks(
                on_focus=lambda tid=task.id, s=sid: self._on_sub_focus(tid, s),
                on_pause=lambda tid=task.id: self._on_pause(tid),
                on_complete=lambda tid=task.id, s=sid: self._on_sub_complete(tid, s),
                on_decompose=lambda tid=task.id, s=sid: self._on_decompose(tid, s),
                on_delete=lambda tid=task.id, s=sid: self._on_sub_delete(tid, s),
            )
            append_subtask_detail_actions(
                self.task_detail_btn_lay,
                sub,
                task_status=task.status,
                current_id=task.current_subtask_id,
                callbacks=callbacks,
            )

        self.task_detail_btn_lay.addStretch(1)

        # 统一按钮高度：不同选中状态按钮组高度不同时，行高变化会改变
        # 详情面板的最小高度，进而把悬浮窗顶高
        row_h = self._detail_btn_row_height()
        for i in range(self.task_detail_btn_lay.count()):
            item = self.task_detail_btn_lay.itemAt(i)
            if item is not None and isinstance(item.widget(), QPushButton):
                item.widget().setFixedHeight(row_h)

    def _detail_btn_row_height(self) -> int:
        """详情面板按钮固定高度（含 QSS padding 与边框）。"""
        return 30

    def _apply_tree_selection_ui(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
    ) -> None:
        self._apply_tree_selection_chrome()
        self._refresh_tree_labels(stats_only=False)
        self._refresh_task_detail_panel(
            since_gold=since_gold,
            since_diamond=since_diamond,
        )

    def _on_tree_select(self, task_id: str, subtask_id: str = "") -> None:
        self._selected_task_id = task_id
        self._selected_subtask_id = subtask_id
        self._sync_add_parent_from_selection()
        since = self.state.since_roll
        self._apply_tree_selection_ui(
            since_gold=since.gold,
            since_diamond=since.diamond,
        )

    def _sync_add_parent_from_selection(self) -> None:
        """选中未完成文件夹时表单挂到其下；选顶层/叶子/已完成分组则根级添加。"""
        parent_id: Optional[str] = None
        if self._selected_subtask_id:
            task = self.manager.get(self._selected_task_id)
            if task is not None:
                sub = task.find_subtask(self._selected_subtask_id)
                if (
                    sub is not None
                    and sub.is_container()
                    and not sub.done
                    and not sub.rewards_claimed
                ):
                    parent_id = sub.id
        self._sub_add_parent_id = parent_id
        self._update_subtask_add_hint()

    def _make_task_root_row(
        self,
        task: Task,
        *,
        selected: bool = False,
    ) -> tuple[TreeRow, QLabel]:
        return make_task_root_row(
            task,
            selected=selected,
            expanded=self._is_task_expanded(task.id),
            on_fold=lambda: self._on_task_toggle_fold(task.id),
            on_select=lambda: self._on_tree_select(task.id),
            pin_label=True,
        )

    def _make_tree_node_row(
        self,
        task: Task,
        sub: Subtask,
        *,
        depth: int,
        selected: bool,
        is_current: bool,
    ) -> tuple[TreeRow, QLabel]:
        return make_tree_node_row(
            self.manager,
            task,
            sub,
            depth=depth,
            selected=selected,
            is_current=is_current,
            current_id=task.current_subtask_id,
            callbacks=SubtaskActionCallbacks(
                on_focus=lambda: self._on_sub_focus(task.id, sub.id),
                on_pause=lambda: self._on_pause(task.id),
                on_complete=lambda: self._on_sub_complete(task.id, sub.id),
                on_decompose=lambda: self._on_decompose(task.id, sub.id),
                on_delete=lambda: self._on_sub_delete(task.id, sub.id),
            ),
            on_fold=lambda: self._on_sub_toggle_fold(task.id, sub.id),
            on_select=lambda: self._on_tree_select(task.id, sub.id),
            pin_label=True,
        )

    def _task_tree_structure_signature(self) -> tuple:
        """仅布局/结构相关字段；选中、聚焦、统计变化不触发整树重建。"""
        parts: list[tuple] = []
        for task in self._widget_tasks():
            expanded = frozenset(self.manager.expanded_subtask_ids(task.id))
            sub_part = (
                visible_subtask_structure(self.manager, task)
                if self._is_task_expanded(task.id)
                else ()
            )
            parts.append((
                task.id,
                task.title,
                expanded,
                sub_part,
            ))
        return (frozenset(self._expanded_task_ids), tuple(parts))

    def _refresh_task_tree_section(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
    ) -> None:
        sig = self._task_tree_structure_signature()
        rebuilt = sig != self._subtask_structure_sig
        if rebuilt:
            self._rebuild_task_tree(
                since_gold=since_gold,
                since_diamond=since_diamond,
            )
        else:
            self._update_task_tree_lines(
                since_gold=since_gold,
                since_diamond=since_diamond,
            )

    def _update_task_tree_lines(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
    ) -> None:
        active = self.state.active_task()
        focus_hint = ""
        if active is not None and active.status == TaskStatus.ACTIVE:
            focus_hint = format_subtasks_focus_hint_html(active)
        if focus_hint:
            self.subtasks_hint.setTextFormat(Qt.RichText)
            set_label_html(self.subtasks_hint, focus_hint)
            self.subtasks_hint.show()
        else:
            self.subtasks_hint.hide()

        self._apply_tree_selection_chrome()
        self._refresh_task_ops_ui(
            since_gold=since_gold,
            since_diamond=since_diamond,
            allow_action_rebuild=True,
        )
        self._sync_subtasks_container_geometry()

    def _rebuild_task_tree(
        self,
        *,
        since_gold: float = 0.0,
        since_diamond: float = 0.0,
    ) -> None:
        self._clear_tree_layout()
        self._subtask_line_labels.clear()
        self._tree_row_widgets.clear()
        self._subtask_structure_sig = None

        tasks = self._widget_tasks()
        if not tasks:
            self.subtasks_scroll.hide()
            self.subtasks_hbar.hide()
            self.subtasks_hint.hide()
            self.subtasks_empty.setText("还没有任务")
            self.subtasks_empty.show()
            return

        self.subtasks_empty.hide()
        self.subtasks_scroll.show()

        if self._selected_task_id:
            if not any(t.id == self._selected_task_id for t in tasks):
                self._selected_task_id = ""
                self._selected_subtask_id = ""
            elif self._selected_subtask_id:
                task = self.manager.get(self._selected_task_id)
                if task is None or task.find_subtask(self._selected_subtask_id) is None:
                    self._selected_subtask_id = ""

        active = self.state.active_task()
        focus_hint = ""
        if active is not None and active.status == TaskStatus.ACTIVE:
            focus_hint = format_subtasks_focus_hint_html(active)
        if focus_hint:
            self.subtasks_hint.setTextFormat(Qt.RichText)
            set_label_html(self.subtasks_hint, focus_hint)
            self.subtasks_hint.show()
        else:
            self.subtasks_hint.hide()

        for task in tasks:
            is_running = task.status == TaskStatus.ACTIVE
            editable = is_running
            task_expanded = self._is_task_expanded(task.id)
            root_selected = (
                task.id == self._selected_task_id and not self._selected_subtask_id
            )

            block, block_layout = make_task_block()

            root_row, root_line = self._make_task_root_row(
                task,
                selected=root_selected,
            )
            self._task_root_rows[task.id] = root_row
            self._task_root_lines[task.id] = root_line
            block_layout.addWidget(root_row)

            if task_expanded:
                active_path = task.active_focus_path_ids() if editable else frozenset()

                if not task.subtasks and is_running:
                    block_layout.addWidget(make_empty_subtasks_hint())
                else:
                    for depth, sub in self.manager.iter_visible_subtasks(task):
                        key = self._sub_line_key(task.id, sub.id)
                        row, line = self._make_tree_node_row(
                            task,
                            sub,
                            depth=depth + 1,
                            selected=(
                                task.id == self._selected_task_id
                                and sub.id == self._selected_subtask_id
                            ),
                            is_current=sub.id in active_path,
                        )
                        self._subtask_line_labels[key] = line
                        self._tree_row_widgets[key] = row
                        sub_selected = (
                            task.id == self._selected_task_id
                            and sub.id == self._selected_subtask_id
                        )
                        sub_block, indent_wrap = wrap_indented_subtask_row(
                            row,
                            depth=depth + 1,
                            selected=sub_selected,
                            focused=sub.id in active_path,
                        )
                        self._subtask_blocks[key] = sub_block
                        block_layout.addWidget(indent_wrap)

            self._task_blocks[task.id] = block
            self.subtasks_layout.addWidget(block, 0, Qt.AlignLeft)

        for task in tasks:
            block = self._task_blocks.get(task.id)
            if block is not None:
                task_selected = (
                    task.id == self._selected_task_id
                    and not self._selected_subtask_id
                )
                apply_task_block_ui(
                    block,
                    is_running=task.status == TaskStatus.ACTIVE,
                    selected=task_selected,
                    focused=bool(task.active_focus_path_ids()),
                )

        for task_id, block in self._task_blocks.items():
            self._install_task_hover_filters(block)

        self.subtasks_layout.addStretch(1)
        self._subtask_structure_sig = self._task_tree_structure_signature()
        self._apply_tree_selection_ui(
            since_gold=since_gold,
            since_diamond=since_diamond,
        )
        self._sync_subtasks_container_geometry()
        self._restore_tree_scroll_anchor()
        self._request_geometry_sync()

    def _on_decompose(self, task_id: str, subtask_id: str) -> None:
        titles = prompt_decompose_titles(self)
        if not titles:
            return
        if self.manager.decompose_subtask(task_id, subtask_id, titles):
            self._selected_task_id = task_id
            self._selected_subtask_id = subtask_id
            self._reveal_subtask_path(task_id, subtask_id)
            self._request_state_sync()

    def _confirm_subtask_delete(self, sub: Subtask, *, has_rewards: bool) -> bool:
        if has_rewards:
            text = f"「{sub.title}」有未领取奖励，确定删除吗？"
        else:
            text = f"确定删除「{sub.title}」吗？"
        return ask_yes_no(self, "删除任务", text)

    def _update_action_visibility(self, active: Task | None) -> None:
        if not self._selected_task_id:
            if active is not None:
                self._selected_task_id = active.id
            else:
                for task in self._widget_tasks():
                    if task.status != TaskStatus.COMPLETED:
                        self._selected_task_id = task.id
                        break

        show_add = False
        if active is not None and active.status != TaskStatus.COMPLETED:
            show_add = True
        elif self._selected_task_id:
            task = self.manager.get(self._selected_task_id)
            show_add = task is not None and task.status != TaskStatus.COMPLETED
        self.subtask_actions.setVisible(show_add)
        if show_add:
            self._update_subtask_add_hint()

        if not self._selected_task_id:
            self.task_detail_panel.hide()
            return
        task = self.manager.get(self._selected_task_id)
        if task is None:
            self.task_detail_panel.hide()
            return
        since = self.state.since_roll
        self._refresh_task_detail_panel(
            since_gold=since.gold,
            since_diamond=since.diamond,
        )

    def _on_pause(self, task_id: str) -> None:
        task = self.manager.get(task_id)
        if task is None or task.status != TaskStatus.ACTIVE:
            return
        self.manager.pause(task_id)
        self._request_state_sync()

    def _on_task_resume(self, task_id: str) -> None:
        t = self.manager.resume(task_id)
        if t is None or t.status != TaskStatus.ACTIVE:
            return
        sub = t.current_subtask()
        if sub is not None:
            self._selected_task_id = task_id
            self._selected_subtask_id = sub.id
            self._reveal_subtask_path(task_id, sub.id)
        self._request_state_sync()

    def _on_task_complete(self, task_id: str) -> None:
        if try_complete_task(
            self,
            self.manager,
            task_id,
            before_slot=self.task_completed.emit,
        ):
            self._request_state_sync()

    def _on_task_delete(self, task_id: str) -> None:
        if try_delete_task(self, self.manager, task_id):
            if self._selected_task_id == task_id:
                self._selected_task_id = ""
                self._selected_subtask_id = ""
            self._request_state_sync()

    def _on_sub_toggle_fold(self, task_id: str, subtask_id: str) -> None:
        if self.manager.toggle_subtask_expand(task_id, subtask_id):
            # 子任务分组折叠后锚定用所属根行回正
            self._remember_tree_scroll_anchor(task_id)
            self._request_local_refresh()

    def _on_sub_focus(self, task_id: str, subtask_id: str) -> None:
        ok = self.manager.start_subtask(task_id, subtask_id)
        if ok:
            self._reveal_subtask_path(task_id, subtask_id)
            self._request_state_sync()

    def _on_sub_complete(self, task_id: str, subtask_id: str) -> None:
        task = self.manager.get(task_id)
        if task is None or task.status == TaskStatus.COMPLETED:
            return
        sub = task.find_subtask(subtask_id)
        if sub is None:
            return
        if sub.is_container():
            if not try_complete_subtask_group(
                self,
                self.manager,
                task_id,
                subtask_id,
                before_slot=self.task_completed.emit,
            ):
                return
            self._request_state_sync()
            return
        was_done = sub.done
        reward = self.manager.complete_and_claim_subtask(task_id, subtask_id)
        if not was_done and sub.done:
            self.task_completed.emit()
        if reward is not None:
            self.subtask_claimed.emit(sub.title, reward)
        self._request_state_sync()

    def _on_sub_delete(self, task_id: str, subtask_id: str) -> None:
        task = self.manager.get(task_id)
        if task is None or task.status == TaskStatus.COMPLETED:
            return
        sub = task.find_subtask(subtask_id)
        if sub is None:
            return
        if subtree_has_unclaimed(sub):
            if not self._confirm_subtask_delete(sub, has_rewards=True):
                return
        elif not sub.done and (
            sub.pending_rewards
            or sub.rollup_operations() > 0
            or sub.children
        ):
            if not self._confirm_subtask_delete(sub, has_rewards=False):
                return
        if not self.manager.delete_subtask(task_id, subtask_id):
            return
        if self._selected_subtask_id == subtask_id:
            self._selected_subtask_id = ""
        if self._sub_add_parent_id == subtask_id:
            self._sub_add_parent_id = None
            self._update_subtask_add_hint()
        self._request_state_sync()

    def _update_subtask_add_hint(self) -> None:
        self.sub_add_btn.setText("添加")
        if self._sub_add_parent_id:
            task = self._subtask_target_task()
            parent = task.find_subtask(self._sub_add_parent_id) if task else None
            if parent is not None:
                title = f"正在向「{parent.title}」添加子任务"
                self.subtask_add_title.setText(title)
                self.subtask_add_title.setToolTip(title)
                self.subtask_input.setPlaceholderText(f"添加到「{parent.title}」下…")
                return
            self._sub_add_parent_id = None
        task = self._subtask_target_task()
        if task is not None:
            title = f"正在向「{task.title}」添加子任务"
            self.subtask_add_title.setText(title)
            self.subtask_add_title.setToolTip(title)
            self.subtask_input.setPlaceholderText(f"添加到「{task.title}」下…")
            return
        self.subtask_add_title.setText("添加子任务")
        self.subtask_add_title.setToolTip("")
        self.subtask_input.setPlaceholderText("子任务标题…")

    def _on_subtask_min_changed(self, value: int) -> None:
        self.state.settings["subtask_default_target_minutes"] = max(1, int(value))
        save_state(self.state)

    def _subtask_target_task(self) -> Task | None:
        """添加子任务所作用的任务：优先当前选中，否则进行中任务。"""
        if self._selected_task_id:
            task = self.manager.get(self._selected_task_id)
            if task is not None and task.status != TaskStatus.COMPLETED:
                return task
        return self.state.active_task()

    def _on_add_subtask(self) -> None:
        task = self._subtask_target_task()
        if task is None:
            return
        title = self.subtask_input.text().strip()
        if not title:
            return
        target_minutes = self.subtask_min_spin.value()
        self.state.settings["subtask_default_target_minutes"] = target_minutes
        sub = self.manager.add_subtask(
            task.id,
            title,
            target_minutes=target_minutes,
            parent_subtask_id=self._sub_add_parent_id,
        )
        if sub is None:
            return
        self._selected_task_id = task.id
        self._selected_subtask_id = sub.id
        self._reveal_subtask_path(task.id, sub.id)
        self.subtask_input.clear()
        self._sub_add_parent_id = None
        self._update_subtask_add_hint()
        self._request_state_sync()

    def _on_add_task(self) -> None:
        title, ok = QInputDialog.getText(self, "新建任务", "任务标题：")
        if not ok:
            return
        title = title.strip()
        if not title:
            return
        self.manager.create(title)
        self._request_state_sync()

    def _apply_task_section(
        self,
        active: Task | None,
        *,
        since_gold: float,
        since_diamond: float,
    ) -> None:
        self._sync_expanded_tasks(active)
        self._refresh_task_tree_section(
            since_gold=since_gold,
            since_diamond=since_diamond,
        )
        self._update_action_visibility(active)