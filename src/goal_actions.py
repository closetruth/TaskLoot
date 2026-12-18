"""目标级操作（完成 / 删除）共享 UI 逻辑。"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtWidgets import QMessageBox, QWidget

from .models import TaskStatus
from .task_manager import TaskManager
from .ui.confirm import ask_yes_no
from .ui.slot_machine import SlotMachineDialog, SlotPrizes, deliver_slot_prizes


def _apply_slot_prizes(manager: TaskManager, prizes: SlotPrizes) -> None:
    """老虎机产出（钱/点/试听券）入账 + 外部发放。"""
    if isinstance(prizes, SlotPrizes):
        deliver_slot_prizes(prizes, manager.state.inventory)


def _confirm_unclaimed(parent: QWidget, count: int) -> bool:
    if count <= 0:
        return True
    return ask_yes_no(
        parent,
        "完成目标",
        f"还有 {count} 个奖励未领取，完成后将一并领取并结算，确定吗？",
    )


def try_complete_goal(
    parent: QWidget,
    manager: TaskManager,
    task_id: str,
    *,
    before_slot: Optional[Callable[[], None]] = None,
) -> bool:
    """尝试完成目标；成功返回 True。弹出老虎机判定额外奖励。"""
    task = manager.get(task_id)
    if task is None or task.status == TaskStatus.COMPLETED:
        return False
    req = manager.completion_requirements(task_id)
    if req is None:
        return False
    unfinished, unclaimed = req
    if unfinished > 0:
        QMessageBox.information(
            parent,
            "提示",
            "请先完成所有子目标，再完成此目标。",
        )
        return False
    if not _confirm_unclaimed(parent, unclaimed):
        return False
    reward = manager.complete(task_id)
    if reward is None:
        return False
    if before_slot is not None:
        before_slot()
    base = reward
    dialog = SlotMachineDialog(base, task_title=f"目标完成 · {task.title}", parent=parent)
    dialog.prize_decided.connect(lambda prizes: _apply_slot_prizes(manager, prizes))
    dialog.exec()
    dialog.deleteLater()
    return True


def try_complete_subtask_group(
    parent: QWidget,
    manager: TaskManager,
    task_id: str,
    subtask_id: str,
    *,
    before_slot: Optional[Callable[[], None]] = None,
) -> bool:
    """尝试完成父分组目标；成功返回 True，并像顶层目标一样弹出老虎机。"""
    task = manager.get(task_id)
    if task is None or task.status == TaskStatus.COMPLETED:
        return False
    sub = task.find_subtask(subtask_id)
    if sub is None or not sub.is_container():
        return False
    req = manager.completion_requirements(task_id, subtask_id)
    if req is None:
        return False
    unfinished, unclaimed = req
    if unfinished > 0:
        QMessageBox.information(
            parent,
            "提示",
            "请先完成所有子目标，再完成此父目标。",
        )
        return False
    if not _confirm_unclaimed(parent, unclaimed):
        return False
    reward = manager.complete_subtask_group(task_id, subtask_id)
    if reward is None:
        return False
    if before_slot is not None:
        before_slot()
    dialog = SlotMachineDialog(
        reward,
        task_title=f"目标完成 · {sub.title}",
        parent=parent,
    )
    dialog.prize_decided.connect(lambda prizes: _apply_slot_prizes(manager, prizes))
    dialog.exec()
    dialog.deleteLater()
    return True


def try_delete_goal(parent: QWidget, manager: TaskManager, task_id: str) -> bool:
    """尝试删除目标；用户确认并删除后返回 True。"""
    task = manager.get(task_id)
    if task is None:
        return False
    if not ask_yes_no(
        parent,
        "删除目标",
        f"确定要删除「{task.title}」吗？\n未领取的奖励将一并丢失。",
    ):
        return False
    manager.delete(task_id)
    return True