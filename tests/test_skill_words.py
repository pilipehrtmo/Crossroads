"""Other spellings, small phrases and typing slips of the same skill (app/skills.py, skill_words.json)."""
import json
import os

import pytest

from app import skills as S
from app import validate as V


@pytest.mark.parametrize("a,b", [
    ("vedio editing", "video editing"), ("grafic design", "graphic design"), ("machne lerning", "machine learning"), ("photografy", "photography"),
    ("fotografi", "photography"), ("desain grafis", "graphic design"), ("吉他手", "guitar"), ("econ", "economics"), ("good at python", "python"),
    ("experience in java", "java"), ("擅長攝影", "photography"), ("python (pandas)", "python"), ("presentations", "presentation"), ("program manager", "program manager"),
    ("prototype", "prototyping"), ("exel", "excel"), ("pytho", "python"), ("docer", "docker"), ("figmp", "figma"), ("news writting", "news writing"), ("physic laboratory", "physics laboratory"), ("tensor flow", "tensorflow"), ("nextjs", "next.js")])
def test_same_skill_written_differently(a, b): assert S.key(a) == S.key(b)


@pytest.mark.parametrize("a,b", [
    ("java", "javascript"), ("canvas", "canva"), ("nuxt", "next.js"), ("vuex", "vue"), ("mssql", "mysql"), ("painting", "printing"), ("banking", "baking"),
    ("pr", "premiere pro"), ("pr", "public relations"), ("drama", "drums"), ("photography", "videography"), ("c", "c++"), ("react", "react native"),
    ("chinese (basic)", "chinese"), ("basic chinese", "chinese"), ("game design", "game development"), ("accounting", "finance"), ("candance", "dance"),
    ("objective-j", "objective-c"), ("cython", "python"), ("jython", "python"), ("chess", "chefs"), ("pandas", "panda3d"), ("plotly", "plot"), ("svelte", "swelte dance")])
def test_different_skills_stay_different(a, b): assert S.key(a) != S.key(b)


def test_ui_ux_designer_is_both(): assert S.tags("UI UX designer") == ["ui design", "ux design"]


def test_names_for_the_suggestions_match_the_server():
    rows = json.load(open(os.path.join("app", "static", "skill-names.json"), encoding="utf-8"))
    assert len(rows) > 800 and V.skill_names_url().startswith("/static/skill-names.json?v=")
    for name, *forms in rows:
        want = S.key(forms[0])
        assert S.key(name) == want, name                       # choosing a suggestion gives the skill it stands for
        assert all(S.key(f) == want for f in forms), name


def test_taiwan_characters_are_kept():
    assert S.s2t("社群媒體") == "社群媒體" and S.key("社群媒體") == S.key("社群媒体") == S.key("social media")
