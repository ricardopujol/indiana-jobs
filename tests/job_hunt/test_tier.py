"""Cases ported from career-ops classify-tier.mjs's inline tests and
tests/classify-tier-position.test.mjs (8ce89bdc492bd17698c72c6245d0638d7af78d39).

MIT License

Copyright (c) 2026 Santiago Fernández de Valderrama

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

import pytest

from src.job_hunt.tier import classify_tier

CASES = {
    "intern": [
        "Software Engineer Intern", "Engineering Intern Program", "Graduate Engineer Program",
        "Intern - Office of the Chief Technology Officer", "Software Engineering Intern, Lead Generation Platform",
        "Marketing Intern - Senior Living Community", "Summer Intern, Director of Product",
        "Graduate Trainee - Head of Retail Division", "Intern Program Coordinator", "Graduate Scheme Analyst",
        "Trainee Program Engineer", "Intern, Associate Dean of Student Life",
        "Student Intern, Office of the Associate Provost", "Summer Intern, Associate Professor Research Group",
        "Graduate Trainee, Office of the Associate Dean",
    ],
    "entry": [
        "Junior Software Engineer", "Software Engineer I", "Junior Developer - Team Lead Support",
        "Junior Staff Accountant", "Associate Software Engineer", "Associate Developer", "Associate Counsel",
        "Associate Attorney", "Associate Editor", "Associate Producer", "Associate Manager",
        "Associate Consultant", "Associate Rector", "Associate Registrar",
        "Entry-Level Associate, Dean of Admissions Office", "Junior Associate Professor Support Specialist",
        "Administrative Associate, Office of the Dean", "Program Associate, Office of the Provost",
        "Research Associate - Professor Smith Laboratory",
        "Postdoctoral Research Associate, Lab of Professor Jane Doe", "Associate Consultant - Dean & Company",
        "Associate Attorney - Provost Umphrey Law Firm", "Associate Manager, Dean Foods",
        "Junior Associate, Dean Witter", "Associate Counsel, Office of the General Counsel",
        "Associate Counsel - Office of General Counsel",
    ],
    "mid": [
        "Software Engineer II", "Software Engineer", "Graduate Engineer", "A.I. Researcher",
        "I.T. Specialist II", "Engineer II - Senior Platform Group",
    ],
    "senior": [
        "Senior Software Engineer", "Staff Engineer", "Principal Engineer", "VP of Engineering",
        "Senior Intern Coordinator", "Lead Software Engineer", "Director of Engineering, Junior Talent",
        "Senior Software Engineer III", "Associate Director, Data Science", "Associate Creative Director",
        "Associate Vice President, Technology", "Associate Principal Scientist", "Associate Chief Nursing Officer",
        "Associate Head of Product", "Associate Director", "Intern Program Director",
        "Internship Program Director", "Graduate Program Director", "Graduate Scheme Lead",
        "Trainee Program Director", "Junior Talent Director", "Junior Talent Lead", "Entry-Level Program Director",
        "Associate Professor", "Associate Research Professor", "Associate Dean", "Associate Dean of Students",
        "Associate Provost", "Associate Chancellor", "Associate Vice Chancellor", "Associate Superintendent",
        "Associate General Counsel", "Associate Vice President", "Associate Partner",
    ],
}


@pytest.mark.parametrize("title,expected", [(t, tier) for tier, titles in CASES.items() for t in titles])
def test_ported_cases(title, expected):
    assert classify_tier(title) == expected


def test_non_string_falls_back_to_mid():
    assert classify_tier(None) == "mid"


def test_audio_titles_read_sensibly():
    assert classify_tier("Junior Sound Designer") == "entry"
    assert classify_tier("Audio Intern") == "intern"
    assert classify_tier("Lead Audio Designer") == "senior"
