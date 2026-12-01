"""
The small extraction questions the importer asks the model (registered in ``ai.TASKS``).

Every task copies words from the text; the answers are checked against the text before they are used.
"""

from .. import ai

IMPORT_TASKS = {
    "role": ai.Task(
        "Copy the job title (position) from the CV entry header, using its exact words. Company names are not "
        "job titles. If there is no job title, answer NONE.",
        (
            ("Acme Corp\nSenior Data Analyst", "Senior Data Analyst"),
            ("Enfermera de quirófano\nHospital La Paz", "Enfermera de quirófano"),
            ("Mercadona", ai.NONE),
            ("Camarero · Restaurante El Puerto", "Camarero"),
            ("Google\nSoftware Engineer", "Software Engineer"),
            ("Profesora de inglés en Academia Lingua", "Profesora de inglés"),
        ),
    ),
    "degree": ai.Task(
        "Copy the degree or qualification name from the education entry, using its exact words. Schools and "
        "universities are not degrees. If there is none, answer NONE.",
        (
            ("Universidad de Sevilla\nGrado en Derecho", "Grado en Derecho"),
            ("Máster en Marketing Digital\nESIC", "Máster en Marketing Digital"),
            ("IES Ramiro de Maeztu", ai.NONE),
            ("MIT\nBSc Computer Science", "BSc Computer Science"),
        ),
    ),
    "name": ai.Task(
        "Copy the full name of the person from the top of the CV, using its exact words. If there is none, "
        "answer NONE.",
        (
            ("Laura\nMartín Gómez\nDISEÑADORA UX\nlaura@mail.com", "Laura Martín Gómez"),
            ("CURRICULUM VITAE\nJohn Smith\nSales Manager", "John Smith"),
            ("Perfil\nDesarrollador web", ai.NONE),
        ),
    ),
    "headline": ai.Task(
        "Copy the professional headline or job title written at the top of the CV, using its exact words. "
        "If there is none, answer NONE.",
        (
            ("Laura\nMartín Gómez\nDISEÑADORA UX\nlaura@mail.com", "DISEÑADORA UX"),
            ("CURRICULUM VITAE\nJohn Smith\nSales Manager | B2B", "Sales Manager | B2B"),
            ("Pedro Ruiz\npedro@mail.com\n600 000 000", ai.NONE),
        ),
    ),
}
IMPORT_TASKS["employer"] = ai.Task(
    "Copy the name of the company or organization where the person worked, from this CV entry, using its exact "
    "words. If there is no company name, answer NONE.",
    (
        ("Puesto: Administrativo\nEmpresa: Gestoría López\nFunciones: nóminas", "Gestoría López"),
        ("Camarero en Restaurante El Puerto, 2019-2020", "Restaurante El Puerto"),
        ("Software Engineer at Globex Corp (2020 - 2022)", "Globex Corp"),
        ("Atención al cliente y reposición", ai.NONE),
    ),
)
IMPORT_TASKS["school"] = ai.Task(
    "Copy the name of the school, university or institute from this education entry, using its exact words. "
    "If there is none, answer NONE.",
    (
        ("Grado en Derecho, Universidad de Sevilla, 2015-2019", "Universidad de Sevilla"),
        ("Estudios: Ciclo Formativo de Gestión\nCentro: IES Ramiro de Maeztu", "IES Ramiro de Maeztu"),
        ("Máster en Marketing Digital", ai.NONE),
    ),
)
ai.TASKS.update(IMPORT_TASKS)
