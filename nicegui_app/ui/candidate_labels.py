"""Shared, non-sensitive explanations for draft and publication choices."""
from nicegui_app.ui.roster_ui_common import L


def candidate_reason_labels():
    return {
        "role": L("不符合這項服務的當值資格", "Does not meet this service's duty eligibility"),
        "training": L("當值日未有有效培訓紀錄", "No valid training record on this duty date"),
        "weekday": L("這天或這項當值不符合個人可當值設定", "Unavailable under this date's availability rules"),
        "scheduling_paused": L("已暫停編更", "Scheduling paused"),
        "membership": L("此日期沒有有效隊籍", "No effective membership on this date"),
        "leave": L("本日已記錄不可當值", "Unavailable on this date"),
        "occupied": L("本日已有其他有效安排", "Another effective assignment on this date"),
        "external_overlap": L("時段與其他隊伍的有效當值重疊", "Overlaps another team's effective duty"),
        "adjacent_occupied": L("相鄰日已有有效常規安排", "Effective regular duty on an adjacent date"),
        "same_day": L("本表同日已安排其他崗位", "Another post on this date in this roster"),
        "adjacent_day": L("本表相鄰日已有安排", "Adjacent-date duty in this roster"),
        "inactive": L("已不在現用名冊", "No longer in the active directory"),
        "weekly_limit": L("已達每週當值次數上限", "Weekly duty limit reached"),
        "period_limit": L("已達統計期間的當值次數上限", "Duty limit for the selected period reached"),
        "unchanged": L("已是目前安排，無需替換", "Already assigned here; no change needed"),
        "plan_conflict": L("整份表另有資格或安排衝突，請先重新核對", "Other eligibility or assignment conflicts require a roster review"),
    }
