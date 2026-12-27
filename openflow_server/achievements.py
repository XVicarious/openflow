"""Server-side achievement catalog and pure evaluator."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AchievementDef:
    code: str
    title: str
    description: str


CATALOG: tuple[AchievementDef, ...] = (
    AchievementDef("first_flow", "First Flow", "Solve your first puzzle."),
    AchievementDef("solved_10", "Getting Flowing", "Solve 10 puzzles."),
    AchievementDef("solved_50", "Pipe Pro", "Solve 50 puzzles."),
    AchievementDef("solved_100", "Flow Master", "Solve 100 puzzles."),
    AchievementDef("solved_500", "Grand Plumber", "Solve 500 puzzles."),
    AchievementDef("explorer_5", "Explorer", "Solve levels in 5 different packs."),
    AchievementDef("explorer_15", "Cartographer", "Solve levels in 15 different packs."),
    AchievementDef("perfect_10", "Perfectionist", "Earn 10 perfect (N-move) solves."),
    AchievementDef("streak_3", "Warming Up", "Reach a 3-day Daily streak."),
    AchievementDef("streak_7", "Dedicated", "Reach a 7-day Daily streak."),
    AchievementDef("streak_30", "Unstoppable", "Reach a 30-day Daily streak."),
    AchievementDef("weekly_1", "Weekend Warrior", "Complete a Weekly challenge."),
    AchievementDef("weekly_4", "Monthly Regular", "Complete 4 Weekly challenges."),
    AchievementDef("sprinter_5", "Sprinter", "Score 5+ in a Time Trial."),
    AchievementDef("sprinter_10", "Speed Demon", "Score 10+ in a Time Trial."),
)


def evaluate_achievements(
    *,
    total_solved: int,
    packs_touched: int,
    perfect_count: int,
    best_streak: int,
    weekly_count: int,
    best_trial_score: int,
) -> list[str]:
    """Return sorted list of achievement codes unlocked by the given stats."""
    checks = [
        ("first_flow", total_solved >= 1),
        ("solved_10", total_solved >= 10),
        ("solved_50", total_solved >= 50),
        ("solved_100", total_solved >= 100),
        ("solved_500", total_solved >= 500),
        ("explorer_5", packs_touched >= 5),
        ("explorer_15", packs_touched >= 15),
        ("perfect_10", perfect_count >= 10),
        ("streak_3", best_streak >= 3),
        ("streak_7", best_streak >= 7),
        ("streak_30", best_streak >= 30),
        ("weekly_1", weekly_count >= 1),
        ("weekly_4", weekly_count >= 4),
        ("sprinter_5", best_trial_score >= 5),
        ("sprinter_10", best_trial_score >= 10),
    ]
    return [code for code, ok in checks if ok]
