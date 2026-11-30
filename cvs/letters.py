"""
Cover letter drafts.

The letter is assembled from facts found in the CV and the job offer (job
title, company, requirements the candidate covers, best achievement). The
motivation paragraph is left as a clearly marked placeholder: it cannot be
derived from the CV and inventing it would make the letter generic.
"""

from .fixes import _latest_role, _years_of_experience, best_achievement_with_org
from .offers import OfferInfo


def _join(items: list[str], lang: str) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + (" and " if lang == "en" else " y ") + items[-1]


def build_letter(data: dict, info: OfferInfo, lang: str = "es") -> str:
    personal = data.get("personal", {})
    name = personal.get("full_name", "").strip() or ("[Your name]" if lang == "en" else "[Tu nombre]")
    contact = " · ".join(x for x in (personal.get("email", ""), personal.get("phone", "")) if x)
    role = personal.get("headline", "").split("|")[0].strip() or _latest_role(data)
    years = _years_of_experience(data)
    matched = info.present[:4]
    achievement, org = best_achievement_with_org(data)
    title, company = info.job_title, info.company

    if lang == "en":
        greeting = f"Dear {company} hiring team," if company else "Dear hiring team,"
        intro = (
            f"I am writing to apply for the {title} position{f' at {company}' if company else ''}."
            if title
            else "I am writing to apply for the position you have published."
        )
        if role:
            intro += f" I am a {role}{f' with {years} years of experience' if years else ''}."
        body = (
            f"Throughout my career I have worked with {_join(matched, lang)}, all of them mentioned in your offer."
            if matched
            else ""
        )
        if achievement:
            body += (
                f" For example, at {org}: {achievement[0].lower() + achievement[1:]}."
                if org
                else f" For example: {achievement[0].lower() + achievement[1:]}."
            )
        motivation = (
            "[Explain in 2-3 sentences why this company and this role interest you: its product, its "
            "industry, the way it works or one of its projects.]"
        )
        closing = f"I attach my CV and would be glad to tell you more in an interview.\n\nKind regards,\n{name}"
    else:
        greeting = f"Estimado equipo de selección de {company}:" if company else "Estimado equipo de selección:"
        intro = (
            f"Me dirijo a ustedes para presentar mi candidatura al puesto de {title}"
            f"{f' en {company}' if company else ''}."
            if title
            else "Me dirijo a ustedes para presentar mi candidatura a la oferta que han publicado."
        )
        if role:
            intro += f" Soy {role}{f' con {years} años de experiencia' if years else ''}."
        body = (
            (f"A lo largo de mi trayectoria he trabajado con {_join(matched, lang)}, aspectos que su oferta menciona.")
            if matched
            else ""
        )
        if achievement:
            lowered = achievement if achievement[:2].isupper() else achievement[0].lower() + achievement[1:]
            body += f" Por ejemplo, en {org}: {lowered}." if org else f" Por ejemplo: {lowered}."
        motivation = (
            "[Explica en 2-3 frases por qué te interesa esta empresa y este puesto: su producto, su "
            "sector, su forma de trabajar o alguno de sus proyectos.]"
        )
        closing = (
            "Adjunto mi currículum y quedo a su disposición para ampliar cualquier información en una "
            f"entrevista.\n\nUn saludo,\n{name}"
        )
    if contact:
        closing += f"\n{contact}"
    return "\n\n".join(p for p in (greeting, intro, body.strip(), motivation, closing) if p)
