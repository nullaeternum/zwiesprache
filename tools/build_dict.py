"""Build data/dict_de.sqlite from the Wiktionary German extract (kaikki.org, CC BY-SA).

Usage: python tools/build_dict.py kaikki.org-dictionary-German.jsonl.gz data/dict_de.sqlite

Tables
  lemma(id, word, pos, article, forms, glosses)      dictionary entries with English meanings
  form(form, lemma, pos, info)                        inflected form -> dictionary form
"""
import gzip
import json
import re
import sqlite3
import sys

POS_KEEP = {"noun", "verb", "adj", "adv", "prep", "conj", "pron", "det", "num", "intj", "particle",
            "article", "contraction", "phrase", "postp", "adj_noun"}
POS_NAME = {"adj": "adjective", "adv": "adverb", "prep": "preposition", "conj": "conjunction", "pron": "pronoun",
            "det": "determiner", "num": "numeral", "intj": "interjection", "postp": "postposition"}
SENSE_TAGS = {"colloquial", "informal", "formal", "dated", "archaic", "obsolete", "rare", "regional", "figurative",
              "transitive", "intransitive", "reflexive", "vulgar", "pejorative", "slang", "literary", "Austria",
              "Switzerland", "Southern-Germany", "dialectal", "poetic", "humorous", "derogatory", "euphemistic"}
GENDER = {"masculine": "der", "feminine": "die", "neuter": "das"}


PERSON = [("first-person", "1st"), ("second-person", "2nd"), ("third-person", "3rd")]


def form_label(tags, pos):
    """Wiktionary inflection tags -> a short readable description."""
    t = set(tags)
    if pos == "verb":
        if "participle" in t:
            return "past participle" if "past" in t else "present participle"
        if "imperative" in t:
            return "imperative " + ("plural" if "plural" in t else "singular")
        if "infinitive" in t:
            return "zu-infinitive" if "zu" in t else "infinitive"
        mood = "subjunctive II" if "subjunctive-ii" in t else "subjunctive I" if "subjunctive-i" in t else \
            "past" if ("past" in t or "preterite" in t) else "present" if "present" in t else ""
        num = "plural" if "plural" in t else "singular" if "singular" in t else ""
        pers = [short for long, short in PERSON if long in t]
        return ("|".join(pers), num, mood) if mood else ""
    if pos == "noun":
        case = next((c for c in ("nominative", "genitive", "dative", "accusative") if c in t), "")
        num = "plural" if "plural" in t else "singular" if "singular" in t else ""
        return " ".join(x for x in (case, num) if x)
    if pos == "adj":
        if "superlative" in t:
            return "superlative"
        if "comparative" in t:
            return "comparative"
        return "declined form"
    return ""


def merge_labels(labels, pos):
    out, verb = [], {}
    for lb in labels:
        if isinstance(lb, tuple):                      # verb person/number/mood: merge the persons
            pers, num, mood = lb
            key = (num, mood)
            verb.setdefault(key, set()).update(x for x in pers.split("|") if x)
        elif lb and lb not in out:
            out.append(lb)
    order = {"1st": 0, "2nd": 1, "3rd": 2}
    for (num, mood), pers in verb.items():
        ps = "/".join(sorted(pers, key=order.get))
        out.append(" ".join(x for x in (f"{ps} person" if ps else "", num, mood) if x))
    if pos == "noun":                                   # "nominative plural · genitive plural" -> "plural (nom., gen.)"
        plural = [x for x in out if x.endswith("plural")]
        if len(plural) >= 3:
            out = [x for x in out if not x.endswith("plural")] + ["plural"]
    return " · ".join(out[:3])


def head_forms(e):
    for h in e.get("head_templates") or []:
        if h.get("name", "").startswith("de-"):
            m = re.search(r"\((.*)\)\s*$", h.get("expansion", ""))
            if m:
                txt = m.group(1)
                txt = re.sub(r"^strong nominative masculine singular \S+,\s*", "", txt)   # adjectives
                return txt
    return ""


def main(src, dst):
    db = sqlite3.connect(dst)
    db.executescript("""
      DROP TABLE IF EXISTS lemma; DROP TABLE IF EXISTS form;
      CREATE TABLE lemma(id INTEGER PRIMARY KEY, word TEXT, pos TEXT, article TEXT, forms TEXT, glosses TEXT);
      CREATE TABLE form(form TEXT, lemma TEXT, pos TEXT, info TEXT);
    """)
    lemmas, forms, seen_forms = [], [], set()
    table_labels = {}
    n = 0
    with gzip.open(src, "rt", encoding="utf-8") as f:
        for line in f:
            n += 1
            e = json.loads(line)
            word, pos = e.get("word"), e.get("pos")
            if not word or pos not in POS_KEEP or len(word) > 60:
                continue
            senses = e.get("senses") or []
            form_of = [s for s in senses if s.get("form_of")]
            real = [s for s in senses if not s.get("form_of") and s.get("glosses")]
            for s in form_of:
                info = re.sub(r"\s+of\s+\S+\s*$", "", " ".join(s.get("glosses") or []).replace("inflection of", "").strip(" :"))
                for fo in s["form_of"]:
                    key = (word, fo["word"], pos)
                    if key not in seen_forms:
                        seen_forms.add(key)
                        forms.append((word, fo["word"], pos, info[:120]))
            if not real:
                continue
            glosses = []
            tagsets = []
            for s in real[:6]:
                g = s["glosses"][-1].strip()
                if not g or g.endswith(":"):
                    continue
                tags = [t for t in (s.get("tags") or []) if t in SENSE_TAGS]
                tagsets.append(s.get("tags") or [])
                glosses.append(f"({', '.join(tags)}) {g}" if tags else g)
            if not glosses:
                continue
            article = ""
            if pos == "noun":
                cnt = {}
                for ts in tagsets:
                    for t in ts:
                        if t in GENDER:
                            cnt[t] = cnt.get(t, 0) + 1
                if cnt:
                    article = GENDER[max(cnt, key=cnt.get)]
            lemmas.append((word, POS_NAME.get(pos, pos), article, head_forms(e), json.dumps(glosses[:5], ensure_ascii=False)))
            # inflected forms from the tables (single words only), with what each form is
            if pos in ("noun", "verb", "adj"):
                for fm in e.get("forms") or []:
                    t = fm.get("form") or ""
                    tags = fm.get("tags") or []
                    if not t or " " in t or t == word or "table-tags" in tags or "inflection-template" in tags \
                            or "class" in tags or "auxiliary" in tags or not re.match(r"^[\wäöüÄÖÜß-]+$", t):
                        continue
                    table_labels.setdefault((t, word, pos), []).append(form_label(tags, pos))
            if n % 50000 == 0:
                print(f"{n} entries, {len(lemmas)} lemmas, {len(forms)} forms", flush=True)
    # forms that only come from tables (no entry of their own): add them with a readable description;
    # forms that have their own entry keep its wording, or get the table description if it had none
    described = {(f[0], f[1], f[2]): i for i, f in enumerate(forms)}
    for key, labels in table_labels.items():
        label = merge_labels(labels, key[2])
        if key in described:
            i = described[key]
            if not forms[i][3]:
                forms[i] = (*forms[i][:3], label)
        else:
            forms.append((*key, label))
    db.executemany("INSERT INTO lemma(word,pos,article,forms,glosses) VALUES(?,?,?,?,?)", lemmas)
    db.executemany("INSERT INTO form VALUES(?,?,?,?)", forms)
    db.executescript("""
      CREATE INDEX lemma_word ON lemma(word);
      CREATE INDEX form_form ON form(form);
      VACUUM;
    """)
    db.commit()
    print(f"done: {len(lemmas)} lemmas, {len(forms)} forms")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
