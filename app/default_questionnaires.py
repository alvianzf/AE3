"""Default Initial Health Questionnaire (EN / NL / FR).

Based on FHC_Initial_Health_Questionnaire_EN.docx — seeded idempotently as
site-wide 'initial' intake questionnaires (practitioner_id IS NULL) so every
practitioner has EN, NL, and FR versions ready out of the box and can
duplicate/customize them (or admins can edit them directly).
"""
from __future__ import annotations

from . import core_store


def _q(
    prompt: str,
    theme: str,
    input_type: str = "text",
    *,
    options: list[str] | None = None,
    allow_other: bool = False,
    columns: list[str] | None = None,
    fixed_rows: list[str] | None = None,
    maps_to: str | None = None,
) -> dict:
    return {
        "prompt": prompt,
        "theme": theme,
        "input_type": input_type,
        "options": options or [],
        "allow_other": allow_other,
        "columns": columns or [],
        "fixed_rows": fixed_rows,
        "maps_to": maps_to,
    }


def _en_questions() -> list[dict]:
    t0 = "How to Complete This Form"
    t1 = "1. Personal and Contact Information"
    t2 = "2. Main Concerns and Goals"
    t3 = "3. Diagnoses, Treatment and Safety"
    t4 = "4. Tests and Family History"
    t5 = "5. Nutrition, Digestion and Hydration"
    t6 = "6. Sleep, Energy and Emotional Well-being"
    t7 = "7. Movement, Pain and Recovery"
    t8 = "8. Menstrual and Menopausal Health"
    t9 = "9. Pregnancy, Urogenital and Sexual Health"
    t10 = "10. Skin, Hair and Other Symptoms"
    t11 = "11. Summary and Consent"

    return [
        _q(
            "Please provide only information known to you. For sensitive questions, you may choose 'prefer not to say'. "
            "If you already have test results or a medication list, you may attach them instead of copying them into the form. "
            "This questionnaire does not replace a medical examination or diagnosis. For acute or serious symptoms, contact a doctor or emergency services.",
            t0,
            "info",
        ),
        _q("Full name", t1, "text", maps_to="client_name"),
        _q("Date of birth", t1, "date", maps_to="client_dob"),
        _q("Phone", t1, "text"),
        _q("Email", t1, "text", maps_to="client_email"),
        _q("Street and number", t1, "text"),
        _q("City / postal code", t1, "text"),
        _q("Marital / relationship status (optional)", t1, "text"),
        _q("Height (optional)", t1, "text"),
        _q("Weight (optional)", t1, "text"),
        _q("Language preference for consultation", t1, "text"),
        _q("Preferred contact method", t1, "choice", options=["Email", "Phone", "SMS", "WhatsApp"]),
        _q("What would you primarily like to achieve through the consultation?", t1, "text"),
        _q("Describe your main health concerns and how they affect your daily life.", t2, "text"),
        _q("When did the concerns begin? What preceded them, and what makes them better or worse?", t2, "text"),
        _q("Current symptom severity (0 = none, 10 = worst possible)", t2, "choice", options=["0–2", "3–4", "5–6", "7–8", "9–10"]),
        _q("What have you already tried, and with what result?", t2, "text"),
        _q("List your three most important priorities for the next 3 months.", t2, "text"),
        _q("How ready do you feel to make changes?", t2, "choice", options=["1–3", "4–6", "7–8", "9–10"]),
        _q("Current and previous diagnoses (including year diagnosed)", t3, "text"),
        _q("Surgeries, hospitalisations, injuries or significant infections (what and when)", t3, "text"),
        _q("Allergies and serious adverse reactions (medications, foods, latex and others)", t3, "text"),
        _q("Medications and Hormone Therapy", t3, "repeater", columns=["Medication / HRT / contraceptive", "Dose", "How often", "Reason and since when"]),
        _q("Nutritional Supplements", t3, "repeater", columns=["Name / brand", "Dose", "How often", "Reason and since when"]),
        _q("Which doctors or therapists are you currently seeing?", t3, "text"),
        _q("Are you currently experiencing any of the following symptoms?", t3, "multi_choice", options=["chest pain", "shortness of breath", "fainting", "unusual bleeding"]),
        _q("If yes, please describe it. Seek urgent medical attention for any sudden or severe symptom.", t3, "text"),
        _q("Blood tests, imaging or other examinations in the past 2 years (date and main result). Please do not state only 'normal'; where possible, include values, units and reference ranges.", t4, "text"),
        _q("Attach test results or relevant documents (optional)", t4, "file"),
        _q("Have you had the following within the recommended interval?", t4, "multi_choice", options=["general preventive check-up", "gynaecological check-up", "mammogram / ultrasound", "cervical screening"]),
        _q("Conditions in your biological family (state the relative and approximate age of onset): cardiovascular disease, diabetes, osteoporosis, cancer, thyroid disease, autoimmune or mental health conditions", t4, "text"),
        _q("Significant life events, prolonged stress or changes in the past 2 years (optional)", t4, "text"),
        _q("Dietary pattern", t5, "choice", options=["unrestricted", "vegetarian", "vegan", "low-carbohydrate", "gluten-free"], allow_other=True),
        _q("Food allergies, intolerances or foods that make you feel unwell, and the symptoms they cause", t5, "text"),
        _q("Typical Workday", t5, "repeater", columns=["What you usually eat", "Drink and approximate amount"], fixed_rows=["Breakfast", "Lunch", "Dinner", "Between meals", "Late meal"]),
        _q("Water per day", t5, "text"),
        _q("Coffee / energy drinks", t5, "text"),
        _q("Alcohol – type, amount and frequency", t5, "text"),
        _q("Smoking / nicotine – amount and frequency", t5, "text"),
        _q("Appetite", t5, "choice", options=["low", "appropriate", "increased", "varies considerably"]),
        _q("Bowel movements – number per day/week", t5, "text"),
        _q("Bristol Stool Scale – most common type 1–7", t5, "text"),
        _q("Urination – frequency", t5, "text"),
        _q("Night-time urination – how many times", t5, "text"),
        _q("Digestive symptoms", t5, "multi_choice", options=["bloating", "reflux", "abdominal pain", "nausea", "gas"], allow_other=True),
        _q("Constipation, diarrhoea, blood in the stool, pain or changes in urination – describe and state duration", t5, "text"),
        _q("Bedtime", t6, "text"),
        _q("Wake-up time", t6, "text"),
        _q("Average sleep duration", t6, "text"),
        _q("Number of night-time awakenings", t6, "text"),
        _q("Sleep is usually", t6, "multi_choice", options=["refreshing", "light / interrupted", "difficulty falling asleep", "waking too early"]),
        _q("Night-time symptoms", t6, "multi_choice", options=["night sweats", "hot flushes", "snoring", "gasping for breath", "restless legs"], allow_other=True),
        _q("Describe your energy throughout the day and typical dips (morning, after meals, afternoon, evening).", t6, "text"),
        _q("Current stress level", t6, "choice", options=["low", "moderate", "high", "very high"]),
        _q("Main sources of stress and what helps you manage them", t6, "text"),
        _q("During the past 2 weeks, have you often experienced", t6, "multi_choice", options=["sadness / hopelessness", "anxiety / tension", "loss of interest", "irritability", "difficulty concentrating"], allow_other=True),
        _q("If you wish, provide further context or describe any support you currently use.", t6, "text"),
        _q("Steps / usual daily movement", t7, "text"),
        _q("Strength training – times per week", t7, "text"),
        _q("Cardiovascular exercise – times per week", t7, "text"),
        _q("Mobility / stretching – times per week", t7, "text"),
        _q("What physical activities do you do, and how do you feel during and after them?", t7, "text"),
        _q("Pain or movement limitation: location, nature, severity 0–10, duration and triggers", t7, "text"),
        _q("Recovery after exertion", t7, "choice", options=["good", "slower", "marked fatigue", "pain lasting >48 hours"]),
        _q("If you have had a hysterectomy, use hormone therapy or do not menstruate for another reason, please state this and answer only the relevant questions.", t8, "info"),
        _q("Age at first period", t8, "text"),
        _q("First day of last menstrual period", t8, "text"),
        _q("Length of the last 4 cycles", t8, "text"),
        _q("Number of bleeding days", t8, "text"),
        _q("Current status", t8, "choice", options=["regular cycle", "irregular cycle", "perimenopause", "postmenopause", "unsure"], allow_other=True),
        _q("Bleeding", t8, "multi_choice", options=["light", "moderate", "heavy", "clots", "spotting between periods"]),
        _q("Pain during menstruation or ovulation: when, severity 0–10, what helps", t8, "text"),
        _q("Symptoms during the past 3 months", t8, "multi_choice", options=["hot flushes", "night sweats", "sleep disturbance", "mood changes", "brain fog", "joint pain", "palpitations", "migraine"], allow_other=True),
        _q("Which symptoms affect your life the most, and how often do they occur?", t8, "text"),
        _q("Gynaecological diagnoses or procedures (e.g. endometriosis, fibroids, PCOS, surgery)", t8, "text"),
        _q("This section is sensitive and optional. Provide only information you consider relevant.", t9, "info"),
        _q("Are you planning a pregnancy in the next 12 months?", t9, "choice", options=["yes", "no", "unsure", "not applicable"]),
        _q("Number of pregnancies", t9, "text"),
        _q("Number of births", t9, "text"),
        _q("Miscarriages / ectopic pregnancies", t9, "text"),
        _q("IVF / fertility treatment", t9, "text"),
        _q("Important information about pregnancies, births or fertility", t9, "text"),
        _q("Urogenital symptoms", t9, "multi_choice", options=["dryness / irritation", "change in discharge", "recurrent infections", "urinary leakage", "urinary urgency", "pain during intercourse"], allow_other=True),
        _q("Describe the duration, triggers and treatment to date for these symptoms.", t9, "text"),
        _q("Sexual health (optional)", t9, "multi_choice", options=["reduced libido", "difficulty with arousal / lubrication", "difficulty reaching orgasm", "dissatisfaction / discomfort", "no concerns"]),
        _q("Anything else that is important for you to share about intimacy or sexual health", t9, "text"),
        _q("Do you experience", t10, "multi_choice", options=["acne", "eczema / psoriasis", "hives", "hair loss", "hair thinning", "nail changes"], allow_other=True),
        _q("Where the symptoms occur, when they began, their severity 0–10, and any relationship to your cycle or stress", t10, "text"),
        _q("Other symptoms or information not covered above", t10, "text"),
        _q("What is most important to you in our work together? What would you like me to know about you?", t11, "text"),
        _q("What barriers may make it difficult to implement recommendations (time, budget, family, work, motivation, health)?", t11, "text"),
        _q(
            "Client Declaration: I confirm that the information provided is true and complete to the best of my knowledge. "
            "I understand that the consultation does not replace medical diagnosis or treatment and that I should not change medication or hormone therapy without consulting the prescribing clinician. "
            "I consent to the processing of the information provided for the preparation and delivery of the consultation in accordance with Functional Health Collaboration privacy information.",
            t11,
            "info",
        ),
        _q("Confirmation and consent", t11, "choice", options=["I confirm and consent"]),
    ]


def _nl_questions() -> list[dict]:
    t0 = "Instructies voor dit formulier"
    t1 = "1. Persoonlijke gegevens en contact"
    t2 = "2. Belangrijkste klachten en doelen"
    t3 = "3. Diagnoses, behandeling en veiligheid"
    t4 = "4. Onderzoeken en familiegeschiedenis"
    t5 = "5. Voeding, spijsvertering en hydratatie"
    t6 = "6. Slaap, energie en emotioneel welzijn"
    t7 = "7. Beweging, pijn en herstel"
    t8 = "8. Menstruele en menopauzale gezondheid"
    t9 = "9. Zwangerschap, urogenitale en seksuele gezondheid"
    t10 = "10. Huid, haar en overige klachten"
    t11 = "11. Samenvatting en toestemming"

    return [
        _q(
            "Vul alleen informatie in die bij u bekend is. Voor gevoelige vragen kunt u kiezen voor 'zeg ik liever niet'. "
            "Als u al testuitslagen of een medicatielijst heeft, kunt u deze bijvoegen in plaats van over te nemen. "
            "Deze vragenlijst vervangt geen medisch onderzoek of diagnose. Neem bij acute of ernstige klachten contact op met een arts of spoeddienst.",
            t0,
            "info",
        ),
        _q("Volledige naam", t1, "text", maps_to="client_name"),
        _q("Geboortedatum", t1, "date", maps_to="client_dob"),
        _q("Telefoonnummer", t1, "text"),
        _q("E-mailadres", t1, "text", maps_to="client_email"),
        _q("Straat en huisnummer", t1, "text"),
        _q("Woonplaats / postcode", t1, "text"),
        _q("Burgerlijke staat / relatie (optioneel)", t1, "text"),
        _q("Lengte (optioneel)", t1, "text"),
        _q("Gewicht (optioneel)", t1, "text"),
        _q("Voorkeurstaal voor het consult", t1, "text"),
        _q("Gewenste contactmethode", t1, "choice", options=["E-mail", "Telefoon", "SMS", "WhatsApp"]),
        _q("Wat wilt u voornamelijk bereiken met het consult?", t1, "text"),
        _q("Beschrijf uw belangrijkste gezondheidsklachten en hoe deze uw dagelijks leven beïnvloeden.", t2, "text"),
        _q("Wanneer zijn de klachten begonnen? Wat ging eraan vooraf en wat maakt ze beter of erger?", t2, "text"),
        _q("Huidige ernst van de klachten (0 = geen, 10 = ergst denkbaar)", t2, "choice", options=["0–2", "3–4", "5–6", "7–8", "9–10"]),
        _q("Wat heeft u al geprobeerd en met welk resultaat?", t2, "text"),
        _q("Noem uw drie belangrijkste prioriteiten voor de komende 3 maanden.", t2, "text"),
        _q("Hoe klaar voelt u zich om veranderingen door te voeren?", t2, "choice", options=["1–3", "4–6", "7–8", "9–10"]),
        _q("Huidige en eerdere diagnoses (inclusief jaar van diagnose)", t3, "text"),
        _q("Operaties, ziekenhuisopnames, blessures of ernstige infecties (wat en wanneer)", t3, "text"),
        _q("Allergieën en ernstige reacties (medicatie, voeding, latex e.a.)", t3, "text"),
        _q("Medicatie en hormoontherapie", t3, "repeater", columns=["Medicatie / HST / anticonceptie", "Dosering", "Hoe vaak", "Reden en sinds wanneer"]),
        _q("Voedingssupplementen", t3, "repeater", columns=["Naam / merk", "Dosering", "Hoe vaak", "Reden en sinds wanneer"]),
        _q("Welke artsen of therapeuten bezoekt u momenteel?", t3, "text"),
        _q("Ervaart u momenteel een van de volgende symptomen?", t3, "multi_choice", options=["pijn op de borst", "kortademigheid", "flauwvallen", "ongewone bloeding"]),
        _q("Zo ja, beschrijf dit. Zoek direct medische hulp bij plotselinge of ernstige klachten.", t3, "text"),
        _q("Bloedonderzoek, beeldvorming of andere onderzoeken in de afgelopen 2 jaar (datum en resultaat). Vermeld indien mogelijk waarden, eenheden en referentiewaarden.", t4, "text"),
        _q("Testuitslagen of relevante documenten bijvoegen (optioneel)", t4, "file"),
        _q("Heeft u de volgende controles binnen de aanbevolen termijn gehad?", t4, "multi_choice", options=["algemene preventieve controle", "gynaecologische controle", "mammogram / echo", "uitstrijkje"]),
        _q("Aandoeningen in uw biologische familie (vermeld familielid en geschatte leeftijd): hart- en vaatziekten, diabetes, osteoporose, kanker, schildklier-, auto-immuun- of psychische aandoeningen", t4, "text"),
        _q("Ingrijpende gebeurtenissen, langdurige stress of veranderingen in de afgelopen 2 jaar (optioneel)", t4, "text"),
        _q("Voedingspatroon", t5, "choice", options=["onbeperkt", "vegetarisch", "veganistisch", "koolhydraatarm", "glutenvrij"], allow_other=True),
        _q("Voedselallergieën, intoleranties of voedingsmiddelen waar u klachten van krijgt", t5, "text"),
        _q("Typische werkdag", t5, "repeater", columns=["Wat u gewoonlijk eet", "Drank en geschatte hoeveelheid"], fixed_rows=["Ontbijt", "Lunch", "Avondeten", "Tussendoortjes", "Late maaltijd"]),
        _q("Water per dag", t5, "text"),
        _q("Koffie / energiedrankjes", t5, "text"),
        _q("Alcohol – soort, hoeveelheid en frequentie", t5, "text"),
        _q("Roken / nicotine – hoeveelheid en frequentie", t5, "text"),
        _q("Eetlust", t5, "choice", options=["laag", "normaal", "verhoogd", "wisselend"]),
        _q("Stoelgang – aantal keer per dag/week", t5, "text"),
        _q("Bristol Stool Scale – meest voorkomend type 1–7", t5, "text"),
        _q("Urineren – frequentie", t5, "text"),
        _q("Nachtelijk urineren – aantal keer", t5, "text"),
        _q("Spijsverteringsklachten", t5, "multi_choice", options=["opgeblazen gevoel", "reflux", "buikpijn", "misselijkheid", "winderigheid"], allow_other=True),
        _q("Obstipatie, diarree, bloed bij de ontlasting, pijn of veranderingen bij het plassen – beschrijf en vermeld duur", t5, "text"),
        _q("Bedtijd", t6, "text"),
        _q("Ontwaaktijd", t6, "text"),
        _q("Gemiddelde slaapduur", t6, "text"),
        _q("Aantal keer wakker per nacht", t6, "text"),
        _q("Slaap is meestal", t6, "multi_choice", options=["verfrissend", "licht / onderbroken", "moeite met inslapen", "te vroeg wakker"]),
        _q("Nachtelijke klachten", t6, "multi_choice", options=["nachtzweten", "opvliegers", "snurken", "ademstops", "rusteloze benen"], allow_other=True),
        _q("Beschrijf uw energie gedurende de dag en typische dips (ochtend, na maaltijden, middag, avond).", t6, "text"),
        _q("Huidig stressniveau", t6, "choice", options=["laag", "matig", "hoog", "zeer hoog"]),
        _q("Belangrijkste bronnen van stress en wat helpt om hiermee om te gaan", t6, "text"),
        _q("Heeft u de afgelopen 2 weken vaak last gehad van", t6, "multi_choice", options=["somberheid / hopeloosheid", "angst / spanning", "verlies van interesse", "prikkelbaarheid", "concentratieproblemen"], allow_other=True),
        _q("Eventuele aanvullende context of ondersteuning die u momenteel gebruikt.", t6, "text"),
        _q("Stappen / gebruikelijke dagelijkse beweging", t7, "text"),
        _q("Krachttraining – keer per week", t7, "text"),
        _q("Cardio – keer per week", t7, "text"),
        _q("Mobiliteit / stretching – keer per week", t7, "text"),
        _q("Welke fysieke activiteiten doet u en hoe voelt u zich tijdens en na afloop?", t7, "text"),
        _q("Pijn of bewegingsbeperking: locatie, aard, ernst 0–10, duur en triggers", t7, "text"),
        _q("Herstel na inspanning", t7, "choice", options=["goed", "trager", "duidelijke vermoeidheid", "pijn >48 uur"]),
        _q("Als u een hysterectomie heeft gehad, hormoontherapie gebruikt of om een andere reden niet menstrueert, vermeld dit en beantwoord alleen relevante vragen.", t8, "info"),
        _q("Leeftijd eerste menstruatie", t8, "text"),
        _q("Eerste dag laatste menstruatie", t8, "text"),
        _q("Duur van de laatste 4 cycli", t8, "text"),
        _q("Aantal bloedingsdagen", t8, "text"),
        _q("Huidige status", t8, "choice", options=["regelmatige cyclus", "onregelmatige cyclus", "perimenopauze", "postmenopauze", "onzeker"], allow_other=True),
        _q("Bloeding", t8, "multi_choice", options=["licht", "matig", "hevig", "stolsels", "tussentijds bloedverlies"]),
        _q("Pijn tijdens menstruatie of ovulatie: wanneer, ernst 0–10, wat helpt", t8, "text"),
        _q("Symptomen in de afgelopen 3 maanden", t8, "multi_choice", options=["opvliegers", "nachtzweten", "slaapverstoring", "stemmingswisselingen", "hersenmist", "gewrichtspijn", "hartkloppingen", "migraine"], allow_other=True),
        _q("Welke symptomen beïnvloeden uw leven het meest en hoe vaak komen ze voor?", t8, "text"),
        _q("Gynaecologische diagnoses of ingrepen (bijv. endometriose, myomen, PCOS, operatie)", t8, "text"),
        _q("Dit onderdeel is gevoelig en optioneel. Deel alleen wat u relevant vindt.", t9, "info"),
        _q("Bent u van plan binnen 12 maanden zwanger te worden?", t9, "choice", options=["ja", "nee", "onzeker", "niet van toepassing"]),
        _q("Aantal zwangerschappen", t9, "text"),
        _q("Aantal bevallingen", t9, "text"),
        _q("Miskramen / buitenbaarmoederlijke zwangerschappen", t9, "text"),
        _q("IVF / vruchtbaarheidsbehandeling", t9, "text"),
        _q("Belangrijke informatie over zwangerschappen, bevallingen of vruchtbaarheid", t9, "text"),
        _q("Urogenitale klachten", t9, "multi_choice", options=["droogheid / irritatie", "verandering in afscheiding", "terugkerende infecties", "urineverlies", "aandrang", "pijn bij het vrijen"], allow_other=True),
        _q("Beschrijf duur, triggers en eerdere behandelingen voor deze klachten.", t9, "text"),
        _q("Seksuele gezondheid (optioneel)", t9, "multi_choice", options=["verminderd libido", "moeite met opwinding / lubricatie", "moeite met orgasme", "ongemak / ontevredenheid", "geen zorgen"]),
        _q("Overige belangrijke informatie over intimiteit of seksuele gezondheid", t9, "text"),
        _q("Heeft u last van", t10, "multi_choice", options=["acne", "eczeem / psoriasis", "netelroos", "haaruitval", "dunner wordend haar", "nagelveranderingen"], allow_other=True),
        _q("Waar treden de klachten op, wanneer begonnen ze, ernst 0–10 en relatie met cyclus of stress", t10, "text"),
        _q("Overige symptomen of informatie die nog niet aan bod is gekomen", t10, "text"),
        _q("Wat is voor u het belangrijkst in onze samenwerking? Wat wilt u dat ik over u weet?", t11, "text"),
        _q("Welke belemmeringen kunnen het opvolgen van adviezen bemoeilijken (tijd, budget, gezin, werk, motivatie, gezondheid)?", t11, "text"),
        _q(
            "Cliëntverklaring: Ik bevestig dat de verstrekte informatie naar beste weten juist en volledig is. "
            "Ik begrijp dat het consult geen medische diagnose of behandeling vervangt en dat ik geen medicatie of hormoontherapie mag wijzigen zonder overleg met de voorschrijvend arts. "
            "Ik geef toestemming voor de verwerking van deze gegevens conform het privacybeleid van Functional Health Collaboration.",
            t11,
            "info",
        ),
        _q("Bevestiging en toestemming", t11, "choice", options=["Ik bevestig en geef toestemming"]),
    ]


def _fr_questions() -> list[dict]:
    t0 = "Instructions pour remplir ce formulaire"
    t1 = "1. Informations personnelles et coordonnées"
    t2 = "2. Préoccupations principales et objectifs"
    t3 = "3. Diagnostics, traitements et sécurité"
    t4 = "4. Examens et antécédents familiaux"
    t5 = "5. Alimentation, digestion et hydratation"
    t6 = "6. Sommeil, énergie et bien-être émotionnel"
    t7 = "7. Activité physique, douleur et récupération"
    t8 = "8. Santé menstruelle et ménopausique"
    t9 = "9. Grossesse, santé urogénitale et sexuelle"
    t10 = "10. Peau, cheveux et autres symptômes"
    t11 = "11. Résumé et consentement"

    return [
        _q(
            "Veuillez ne fournir que les informations que vous connaissez. Pour les questions sensibles, vous pouvez choisir « préfère ne pas répondre ». "
            "Si vous disposez déjà de résultats d'analyses ou d'une liste de médicaments, vous pouvez les joindre plutôt que de les recopier. "
            "Ce questionnaire ne remplace pas un examen ni un diagnostic médical. En cas de symptômes aigus ou graves, contactez un médecin ou les urgences.",
            t0,
            "info",
        ),
        _q("Nom complet", t1, "text", maps_to="client_name"),
        _q("Date de naissance", t1, "date", maps_to="client_dob"),
        _q("Téléphone", t1, "text"),
        _q("E-mail", t1, "text", maps_to="client_email"),
        _q("Rue et numéro", t1, "text"),
        _q("Ville / code postal", t1, "text"),
        _q("Situation familiale (facultatif)", t1, "text"),
        _q("Taille (facultatif)", t1, "text"),
        _q("Poids (facultatif)", t1, "text"),
        _q("Langue préférée pour la consultation", t1, "text"),
        _q("Moyen de contact préféré", t1, "choice", options=["E-mail", "Téléphone", "SMS", "WhatsApp"]),
        _q("Que souhaitez-vous principalement obtenir grâce à la consultation ?", t1, "text"),
        _q("Décrivez vos principales préoccupations de santé et leur impact sur votre vie quotidienne.", t2, "text"),
        _q("Quand les troubles ont-ils commencé ? Qu'est-ce qui les a précédés et qu'est-ce qui les améliore ou les aggrave ?", t2, "text"),
        _q("Intensité actuelle des symptômes (0 = aucun, 10 = pire possible)", t2, "choice", options=["0–2", "3–4", "5–6", "7–8", "9–10"]),
        _q("Qu'avez-vous déjà essayé et avec quel résultat ?", t2, "text"),
        _q("Énumérez vos trois priorités les plus importantes pour les 3 prochains mois.", t2, "text"),
        _q("À quel point vous sentez-vous prêt(e) à apporter des changements ?", t2, "choice", options=["1–3", "4–6", "7–8", "9–10"]),
        _q("Diagnostics actuels et antérieurs (y compris l'année du diagnostic)", t3, "text"),
        _q("Chirurgies, hospitalisations, blessures ou infections importantes (quoi et quand)", t3, "text"),
        _q("Allergies et réactions indésirables graves (médicaments, aliments, latex, autres)", t3, "text"),
        _q("Médicaments et hormonothérapie", t3, "repeater", columns=["Médicament / THM / contraceptif", "Dose", "Fréquence", "Raison et depuis quand"]),
        _q("Compléments alimentaires", t3, "repeater", columns=["Nom / marque", "Dose", "Fréquence", "Raison et depuis quand"]),
        _q("Quels médecins ou thérapeutes consultez-vous actuellement ?", t3, "text"),
        _q("Présentez-vous actuellement l'un des symptômes suivants ?", t3, "multi_choice", options=["douleur thoracique", "essoufflement", "évanouissement", "saignements inhabituels"]),
        _q("Si oui, veuillez décrire. Consultez un médecin en urgence en cas de symptôme soudain ou sévère.", t3, "text"),
        _q("Analyses sanguines, imagerie ou autres examens au cours des 2 dernières années (date et résultat principal). Indiquez si possible les valeurs, unités et plages de référence.", t4, "text"),
        _q("Joindre des résultats d'examens ou documents pertinents (facultatif)", t4, "file"),
        _q("Avez-vous effectué les examens suivants dans l'intervalle recommandé ?", t4, "multi_choice", options=["bilan préventif général", "contrôle gynécologique", "mammographie / échographie", "frottis cervical"]),
        _q("Antécédents dans votre famille biologique (lien de parenté et âge approximatif) : maladies cardiovasculaires, diabète, ostéoporose, cancer, thyroïde, maladies auto-immunes ou troubles psychiques", t4, "text"),
        _q("Événements de vie marquants, stress prolongé ou changements au cours des 2 dernières années (facultatif)", t4, "text"),
        _q("Régime alimentaire", t5, "choice", options=["sans restriction", "végétarien", "végan", "pauvre en glucides", "sans gluten"], allow_other=True),
        _q("Allergies alimentaires, intolérances ou aliments qui vous indisposent, et symptômes associés", t5, "text"),
        _q("Journée de travail type", t5, "repeater", columns=["Ce que vous mangez habituellement", "Boisson et quantité approximative"], fixed_rows=["Petit-déjeuner", "Déjeuner", "Dîner", "Collations", "Repas tardif"]),
        _q("Eau par jour", t5, "text"),
        _q("Café / boissons énergisantes", t5, "text"),
        _q("Alcool – type, quantité et fréquence", t5, "text"),
        _q("Tabac / nicotine – quantité et fréquence", t5, "text"),
        _q("Appétit", t5, "choice", options=["faible", "normal", "augmenté", "très variable"]),
        _q("Selles – fréquence par jour/semaine", t5, "text"),
        _q("Échelle de Bristol – type le plus fréquent (1–7)", t5, "text"),
        _q("Mictions – fréquence", t5, "text"),
        _q("Mictions nocturnes – combien de fois", t5, "text"),
        _q("Symptômes digestifs", t5, "multi_choice", options=["ballonnements", "reflux", "douleurs abdominales", "nausées", "gaz"], allow_other=True),
        _q("Constipation, diarrhée, sang dans les selles, douleur ou changement urinaire – décrivez et précisez la durée", t5, "text"),
        _q("Heure du coucher", t6, "text"),
        _q("Heure du réveil", t6, "text"),
        _q("Durée moyenne du sommeil", t6, "text"),
        _q("Nombre de réveils nocturnes", t6, "text"),
        _q("Le sommeil est habituellement", t6, "multi_choice", options=["réparateur", "léger / interrompu", "difficulté d'endormissement", "réveil trop précoce"]),
        _q("Symptômes nocturnes", t6, "multi_choice", options=["sueurs nocturnes", "bouffées de chaleur", "ronflements", "pauses respiratoires", "jambes sans repos"], allow_other=True),
        _q("Décrivez votre niveau d'énergie au fil de la journée et vos baisses typiques (matin, après les repas, après-midi, soir).", t6, "text"),
        _q("Niveau de stress actuel", t6, "choice", options=["faible", "modéré", "élevé", "très élevé"]),
        _q("Principales sources de stress et ce qui vous aide à les gérer", t6, "text"),
        _q("Au cours des 2 dernières semaines, avez-vous souvent ressenti", t6, "multi_choice", options=["tristesse / désespoir", "anxiété / tension", "perte d'intérêt", "irritabilité", "difficulté de concentration"], allow_other=True),
        _q("Si vous le souhaitez, apportez des précisions ou décrivez tout soutien dont vous bénéficiez actuellement.", t6, "text"),
        _q("Pas / activité quotidienne habituelle", t7, "text"),
        _q("Renforcement musculaire – fois par semaine", t7, "text"),
        _q("Exercice cardiovasculaire – fois par semaine", t7, "text"),
        _q("Mobilité / étirements – fois par semaine", t7, "text"),
        _q("Quelles activités physiques pratiquez-vous et comment vous sentez-vous pendant et après ?", t7, "text"),
        _q("Douleur ou limitation de mouvement : localisation, nature, intensité 0–10, durée et déclencheurs", t7, "text"),
        _q("Récupération après l'effort", t7, "choice", options=["bonne", "plus lente", "fatigue marquée", "douleur >48 heures"]),
        _q("Si vous avez subi une hystérectomie, suivez une hormonothérapie ou n'avez plus de règles pour une autre raison, veuillez l'indiquer et ne répondre qu'aux questions pertinentes.", t8, "info"),
        _q("Âge des premières règles", t8, "text"),
        _q("Premier jour des dernières règles", t8, "text"),
        _q("Durée des 4 derniers cycles", t8, "text"),
        _q("Nombre de jours de saignement", t8, "text"),
        _q("Statut actuel", t8, "choice", options=["cycle régulier", "cycle irrégulier", "périménopause", "ménopause", "incertaine"], allow_other=True),
        _q("Saignements", t8, "multi_choice", options=["légers", "modérés", "abondants", "caillots", "spotting entre les règles"]),
        _q("Douleurs pendant les règles ou l'ovulation : quand, intensité 0–10, ce qui soulage", t8, "text"),
        _q("Symptômes au cours des 3 derniers mois", t8, "multi_choice", options=["bouffées de chaleur", "sueurs nocturnes", "troubles du sommeil", "changements d'humeur", "brouillard cérébral", "douleurs articulaires", "palpitations", "migraine"], allow_other=True),
        _q("Quels symptômes affectent le plus votre quotidien et à quelle fréquence surviennent-ils ?", t8, "text"),
        _q("Diagnostics ou interventions gynécologiques (ex. endométriose, fibromes, SOPK, chirurgie)", t8, "text"),
        _q("Cette section est sensible et facultative. Ne fournissez que les informations que vous jugez pertinentes.", t9, "info"),
        _q("Envisagez-vous une grossesse dans les 12 prochains mois ?", t9, "choice", options=["oui", "non", "incertaine", "non applicable"]),
        _q("Nombre de grossesses", t9, "text"),
        _q("Nombre d'accouchements", t9, "text"),
        _q("Fausses couches / grossesses extra-utérines", t9, "text"),
        _q("FIV / traitement de fertilité", t9, "text"),
        _q("Informations importantes concernant les grossesses, accouchements ou la fertilité", t9, "text"),
        _q("Symptômes urogénitaux", t9, "multi_choice", options=["sécheresse / irritation", "changement de pertes", "infections récurrentes", "fuites urinaires", "urgences urinaires", "douleur pendant les rapports"], allow_other=True),
        _q("Décrivez la durée, les déclencheurs et les traitements suivis jusqu'ici.", t9, "text"),
        _q("Santé sexuelle (facultatif)", t9, "multi_choice", options=["baisse de libido", "difficulté d'excitation / lubrification", "difficulté à atteindre l'orgasme", "insatisfaction / inconfort", "aucune préoccupation"]),
        _q("Toute autre information importante concernant votre intimité ou votre santé sexuelle", t9, "text"),
        _q("Présentez-vous", t10, "multi_choice", options=["acné", "eczéma / psoriasis", "urticaire", "perte de cheveux", "cheveux clairsemés", "changements des ongles"], allow_other=True),
        _q("Où les symptômes apparaissent-ils, quand ont-ils débuté, intensité 0–10 et lien éventuel avec le cycle ou le stress", t10, "text"),
        _q("Autres symptômes ou informations non abordés ci-dessus", t10, "text"),
        _q("Qu'est-ce qui est le plus important pour vous dans notre accompagnement ? Que souhaitez-vous que je sache ?", t11, "text"),
        _q("Quels obstacles pourraient rendre difficile l'application des recommandations (temps, budget, famille, travail, motivation, santé) ?", t11, "text"),
        _q(
            "Déclaration du client : Je confirme que les informations fournies sont exactes et complètes à ma connaissance. "
            "Je comprends que la consultation ne remplace pas un diagnostic ou un traitement médical et que je ne dois pas modifier mon traitement sans consulter le médecin prescripteur. "
            "J'accepte le traitement des informations fournies pour la préparation et la réalisation de la consultation conformément à la politique de confidentialité de Functional Health Collaboration.",
            t11,
            "info",
        ),
        _q("Confirmation et consentement", t11, "choice", options=["Je confirme et j'accepte"]),
    ]


DEFAULT_INITIAL_QUESTIONNAIRES: list[dict] = [
    {
        "language": "en",
        "title": "Initial Health Questionnaire (for Women)",
        "questions": _en_questions(),
    },
    {
        "language": "nl",
        "title": "Initiële Gezondheidsvragenlijst (voor Vrouwen)",
        "questions": _nl_questions(),
    },
    {
        "language": "fr",
        "title": "Questionnaire de Santé Initial (pour Femmes)",
        "questions": _fr_questions(),
    },
]


def ensure_default_initial_questionnaires() -> list[dict]:
    """Idempotently seed the site-wide EN/NL/FR default initial health
    questionnaires (practitioner_id IS NULL, kind='initial') if none exist yet
    for each language. Existing admin/default questionnaires are never overwritten."""
    existing = core_store.list_questionnaires(practitioner_id=None)
    existing_langs = {
        (q.get("language") or "en")
        for q in existing
        if q.get("practitioner_id") is None and q.get("kind") == "initial"
    }
    created: list[dict] = []
    for spec in DEFAULT_INITIAL_QUESTIONNAIRES:
        if spec["language"] in existing_langs:
            continue
        created.append(
            core_store.create_questionnaire(
                title=spec["title"],
                questions=spec["questions"],
                created_by="system",
                practitioner_id=None,
                kind="initial",
                language=spec["language"],
            )
        )
    return created
