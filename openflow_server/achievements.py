"""Server-side achievement catalog and pure evaluator."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AchievementDef:
    code: str
    title: str
    description: str
    category: str = "solves"
    target: int = 1
    dormant: bool = False


CATALOG: tuple[AchievementDef, ...] = (
    # Solves
    AchievementDef("first_flow", "First Flow", "Solve your first puzzle.", "solves", 1),
    AchievementDef("solved_10", "Getting Flowing", "Solve 10 puzzles.", "solves", 10),
    AchievementDef("solved_50", "Pipe Pro", "Solve 50 puzzles.", "solves", 50),
    AchievementDef("solved_100", "Flow Master", "Solve 100 puzzles.", "solves", 100),
    AchievementDef("solved_250", "Conduit Veteran", "Solve 250 puzzles.", "solves", 250),
    AchievementDef("solved_500", "Grand Plumber", "Solve 500 puzzles.", "solves", 500),
    AchievementDef("solved_1000", "Grid Architect", "Solve 1,000 puzzles.", "solves", 1000),
    AchievementDef("solved_2500", "Infinite Flow", "Solve 2,500 puzzles.", "solves", 2500),
    # Mastery
    AchievementDef("perfect_1", "Clean Sweep", "Earn your first perfect (N-move, no-hint) solve.", "mastery", 1),
    AchievementDef("perfect_10", "Perfectionist", "Earn 10 perfect (N-move, no-hint) solves.", "mastery", 10),
    AchievementDef("perfect_50", "Precision Engineer", "Earn 50 perfect solves.", "mastery", 50),
    AchievementDef("perfect_150", "Flawless Master", "Earn 150 perfect solves.", "mastery", 150),
    AchievementDef("min_line_1", "Single Stroke", "Solve a Linked puzzle in the minimum number of lines.", "mastery", 1),
    AchievementDef("min_line_25", "Chain Virtuoso", "Solve 25 Linked puzzles in the minimum number of lines.", "mastery", 25),
    # Packs
    AchievementDef("explorer_5", "Explorer", "Solve levels in 5 different packs.", "packs", 5),
    AchievementDef("explorer_15", "Cartographer", "Solve levels in 15 different packs.", "packs", 15),
    AchievementDef("explorer_30", "World Traveler", "Solve levels in 30 different packs.", "packs", 30),
    AchievementDef("pack_clear_1", "Pack Finisher", "Complete every level in a full pack.", "packs", 1),
    AchievementDef("pack_clear_5", "Pack Conqueror", "Complete every level in 5 full packs.", "packs", 5),
    AchievementDef("pack_perfected_1", "Golden Pack", "Earn a perfect solve on every level in a full pack.", "packs", 1),
    AchievementDef("sampler_5", "Taste Tester", "Solve levels in 5 different Sample packs.", "packs", 5),
    # Mechanics & Giants
    AchievementDef("walls_25", "Wall Runner", "Solve 25 levels in Walls packs.", "mechanics", 25),
    AchievementDef("warps_25", "Portal Jumper", "Solve 25 levels in Warps packs.", "mechanics", 25),
    AchievementDef("links_25", "Chain Linker", "Solve 25 levels in Links packs.", "mechanics", 25),
    AchievementDef("bridges_25", "Bridge Builder", "Solve 25 levels in Bridges or Knots packs.", "mechanics", 25),
    AchievementDef("giant_1", "Giant Slayer", "Solve a 15x15+ board without hints.", "mechanics", 1),
    AchievementDef("giant_25", "Colossus", "Solve 25 boards of size 15x15+ without hints.", "mechanics", 25),
    # Time Trial
    AchievementDef("sprinter_5", "Sprinter", "Score 5+ in a Time Trial.", "timetrial", 5),
    AchievementDef("sprinter_10", "Speed Demon", "Score 10+ in a Time Trial.", "timetrial", 10),
    AchievementDef("sprinter_15", "Lightning Reflexes", "Score 15+ in a Time Trial.", "timetrial", 15),
    # Dormant in v1.0.0 UI until Post-1.0 Challenge Tracks (1.1+ Week 2)
    AchievementDef("streak_3", "Warming Up", "Reach a 3-day Daily streak.", "challenges", 3, dormant=True),
    AchievementDef("streak_7", "Dedicated", "Reach a 7-day Daily streak.", "challenges", 7, dormant=True),
    AchievementDef("streak_30", "Unstoppable", "Reach a 30-day Daily streak.", "challenges", 30, dormant=True),
    AchievementDef("weekly_1", "Weekend Warrior", "Complete a Weekly challenge.", "challenges", 1, dormant=True),
    AchievementDef("weekly_4", "Monthly Regular", "Complete 4 Weekly challenges.", "challenges", 4, dormant=True),
)

V1_CATALOG: tuple[AchievementDef, ...] = tuple(a for a in CATALOG if not a.dormant)
VALID_CODES: frozenset[str] = frozenset(a.code for a in CATALOG)


def evaluate_achievements(
    *,
    total_solved: int,
    packs_touched: int,
    perfect_count: int,
    best_streak: int = 0,
    weekly_count: int = 0,
    best_trial_score: int = 0,
    min_line_count: int = 0,
    packs_cleared: int = 0,
    packs_perfected: int = 0,
    sample_packs_touched: int = 0,
    walls_solved: int = 0,
    warps_solved: int = 0,
    links_solved: int = 0,
    bridges_solved: int = 0,
    giant_solved: int = 0,
) -> list[str]:
    """Return ordered list of achievement codes unlocked by the given stats."""
    checks = [
        ("first_flow", total_solved >= 1),
        ("solved_10", total_solved >= 10),
        ("solved_50", total_solved >= 50),
        ("solved_100", total_solved >= 100),
        ("solved_250", total_solved >= 250),
        ("solved_500", total_solved >= 500),
        ("solved_1000", total_solved >= 1000),
        ("solved_2500", total_solved >= 2500),
        ("perfect_1", perfect_count >= 1),
        ("perfect_10", perfect_count >= 10),
        ("perfect_50", perfect_count >= 50),
        ("perfect_150", perfect_count >= 150),
        ("min_line_1", min_line_count >= 1),
        ("min_line_25", min_line_count >= 25),
        ("explorer_5", packs_touched >= 5),
        ("explorer_15", packs_touched >= 15),
        ("explorer_30", packs_touched >= 30),
        ("pack_clear_1", packs_cleared >= 1),
        ("pack_clear_5", packs_cleared >= 5),
        ("pack_perfected_1", packs_perfected >= 1),
        ("sampler_5", sample_packs_touched >= 5),
        ("walls_25", walls_solved >= 25),
        ("warps_25", warps_solved >= 25),
        ("links_25", links_solved >= 25),
        ("bridges_25", bridges_solved >= 25),
        ("giant_1", giant_solved >= 1),
        ("giant_25", giant_solved >= 25),
        ("sprinter_5", best_trial_score >= 5),
        ("sprinter_10", best_trial_score >= 10),
        ("sprinter_15", best_trial_score >= 15),
        ("streak_3", best_streak >= 3),
        ("streak_7", best_streak >= 7),
        ("streak_30", best_streak >= 30),
        ("weekly_1", weekly_count >= 1),
        ("weekly_4", weekly_count >= 4),
    ]
    return [code for code, ok in checks if ok]
