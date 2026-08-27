"""
modes package — все режимы фонового цикла Koan.

Разбит из монолитного modes.py (~4191 строк) на фокусные модули:
  base.py           — константы, шаблоны промптов, BaseMixin (общие хелперы)
  reflect.py        — ReflectMixin (_do_reflect, генерация размышлений)
  review.py         — ReviewMixin (_do_review, ревью рефлексий и задач)
  housekeep.py      — HousekeepMixin (_do_housekeep, дедупликация задач)
  audit.py          — AuditMixin (_do_audit, _run_tool_gap_detector)
  rebalance.py      — RebalanceMixin (_do_rebalance, LLM-ребалансировка)
  context_process.py — ContextProcessMixin (_do_context_process)
  digest.py         — DigestMixin (_do_digest, периодическая сводка)
  task.py           — TaskMixin (_do_task, планирование, выполнение)
  learn.py          — LearnMixin (_do_learn, обучение из интернета)
"""

from .base import BaseMixin
from .reflect import ReflectMixin
from .review import ReviewMixin
from .housekeep import HousekeepMixin
from .audit import AuditMixin
from .rebalance import RebalanceMixin
from .context_process import ContextProcessMixin
from .digest import DigestMixin
from .task import TaskMixin
from .learn import LearnMixin
from .knowledge_process import KnowledgeProcessMixin
from .self_review import SelfReviewMixin
from .research import ResearchMixin
from .strategy import StrategyMixin
from .monitor import MonitorMixin
from .channel_sync import ChannelSyncMixin
from .device_patterns import DevicePatternsMixin
from .device_learn import DeviceLearnMixin
from .resource_learn import ResourceLearnMixin
from .recipe_builder import RecipeBuilderMixin
from .goals_planner import GoalsPlannerMixin


class ModesMixin(
    ReflectMixin,
    ReviewMixin,
    HousekeepMixin,
    AuditMixin,
    RebalanceMixin,
    ContextProcessMixin,
    DigestMixin,
    TaskMixin,
    LearnMixin,
    ResearchMixin,
    StrategyMixin,
    MonitorMixin,
    ChannelSyncMixin,
    KnowledgeProcessMixin,
    SelfReviewMixin,
    DevicePatternsMixin,
    DeviceLearnMixin,
    ResourceLearnMixin,
    RecipeBuilderMixin,
    GoalsPlannerMixin,
    BaseMixin,
):
    """Composed mixin: все режимы фонового цикла Koan."""


__all__ = ["ModesMixin", "ResourceLearnMixin"]
