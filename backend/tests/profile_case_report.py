"""
Print an expected-vs-actual table for every Sprint 1 and Sprint 2 profile case,
using the classifier directly. Output is Markdown, ready to save as evidence.

Run from the backend directory:
    cd ~/outlook-ai/backend
    python3 tests/profile_case_report.py > ../docs/profile-case-report.md
"""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # backend/

import profile_classifier as pc  # noqa: E402

KNOWN_GAP = "Known Sprint 2 gap (expected failure)"

# (case, contact turns, expected categories, expected do_not_contact, note)
CASES = [
    ("1. Patient safety course",
     ["Buenas tardes, quisiera información sobre el curso de seguridad del paciente. ¿Cuándo inicia la próxima cohorte y cuál es el costo?",
      "Perfecto, gracias. Lo consulto con mi jefe y le escribo."],
     ["Training"], False, ""),
    ("2. Hospital survey",
     ["Hola, soy de calidad del Hospital Nacional. Nos invitaron a participar en la encuesta de cultura de seguridad. ¿Cómo la aplicamos al personal?",
      "Gracias, lo reviso con el comité de calidad."],
     ["Research"], False, ""),
    ("3. Leadership training (Portuguese)",
     ["Boa tarde. Temos interesse em formação em liderança para gestores hospitalares. Vocês oferecem algo nessa linha?",
      "Por favor, envie."],
     ["Training"], False, KNOWN_GAP),
    ("4. Survey and training together",
     ["Estamos aplicando la encuesta de cultura de seguridad este año y además queremos capacitar a 20 jefes de servicio. ¿Se puede hacer todo con ustedes?",
      "Idealmente antes de fin de año. Les escribo cuando tenga la aprobación."],
     ["Research", "Training"], False, KNOWN_GAP),
    ("5. Vendor offering services",
     ["Good morning, we're a translation services company and would like to offer our services for your training materials."],
     [], False, "No automatic Other (Sprint 3 planning)"),
    ("6. Too short to classify", ["Info?"], [], False, ""),
    ("7. Asked not to be contacted",
     ["Gracias, pero por favor no me contacten más."], [], True, ""),
    ("8. Generic course inquiry",
     ["¿Todavía hay cupo para el curso de octubre?", "Gracias, me inscribo esta semana."],
     ["Training"], False, KNOWN_GAP),
    ("12a. Interest change (January)",
     ["¿Tienen algo de liderazgo para jefes de enfermería?"], ["Training"], False, ""),
    ("12b. Interest change (June)",
     ["Ya no estoy en ese rol. Ahora llevo calidad y me interesa la encuesta de cultura de seguridad."],
     ["Research"], False, ""),
    ("13. Voice note", ["[audio]", "[audio]"], [], False, ""),
    ("14. Forwarded for a friend",
     ["Hola, me reenviaron esto de un colega: \"Inscripciones abiertas para el diplomado de seguridad del paciente.\" ¿Es de ustedes?",
      "Es para una amiga, yo se lo paso."],
     ["Training"], False, "Third-party interest is an outreach decision, not tested here"),
    ("15. Opt-out after real interest",
     ["Buenas, ¿cuánto cuesta el diplomado de seguridad del paciente?",
      "Gracias. Está fuera de nuestro presupuesto por ahora, mejor no me escriban más sobre cursos."],
     ["Training"], True, ""),
]

NOT_CLASSIFIER = [
    ("9. Group chat", "Not a classifier decision"),
    ("10. Returning contact", "Covered by persistence/integration tests"),
    ("11. Two number formats", "Known limitation, identity resolution (Team A)"),
]


def run(turns):
    cats, interests, dnc = [], [], False
    for t in turns:
        r = pc.classify_profile_text(t)
        for c in r.get("categories") or []:
            if c not in cats:
                cats.append(c)
        for i in r.get("activate_interests") or []:
            label = str(i.get("label") or i.get("key"))
            if label not in interests:
                interests.append(label)
        if r.get("do_not_contact"):
            dnc = True
    return sorted(cats), interests, dnc


def fmt(cats):
    return ", ".join(cats) or "(none)"


def main():
    print(f"# Team B Profile Cases — Expected vs Actual\n")
    print(f"Generated {date.today().isoformat()} by `tests/profile_case_report.py`.\n")
    print("| Case | Expected category | Actual category | Expected do_not_contact | Actual do_not_contact | Actual interests | Result | Notes |")
    print("|---|---|---|---|---|---|---|---|")
    passed = failed = 0
    for name, turns, exp_cats, exp_dnc, note in CASES:
        cats, interests, dnc = run(turns)
        ok = cats == sorted(exp_cats) and dnc == exp_dnc
        if ok:
            passed += 1
        else:
            failed += 1
        result = "PASS" if ok else ("EXPECTED FAIL" if note == KNOWN_GAP else "FAIL")
        print(f"| {name} | {fmt(sorted(exp_cats))} | {fmt(cats)} | {exp_dnc} | {dnc} | "
              f"{', '.join(interests) or '(none)'} | {result} | {note} |")
    for name, why in NOT_CLASSIFIER:
        print(f"| {name} | n/a | n/a | n/a | n/a | n/a | SKIPPED | {why} |")
    print(f"\nClassifier cases: {passed} pass, {failed} not passing "
          f"(of which known gaps are marked EXPECTED FAIL).")


if __name__ == "__main__":
    main()
