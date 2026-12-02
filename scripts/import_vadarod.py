"""Импорт синтетических данных Vadarod (docx из архива «Хакатон.rar») в JSON-фикстуры банка-заглушки.

Данные переносятся КАК ЕСТЬ, включая намеренные ловушки (NULL, дубли контрагентов, чужие счета в балансах,
IBAN с неверной контрольной суммой) — по ним жюри проверяет обработку ошибок.

Запуск: python -m scripts.import_vadarod "<папка, куда распакован Хакатон.rar>"
Нужен python-docx (pip install python-docx).
"""
import json
import re
import sys
from pathlib import Path

import docx

OUT = Path(__file__).resolve().parent.parent / "bank" / "data" / "vadarod"


def doc_lines(path: Path) -> list[str]:
    d = docx.Document(str(path))
    out = []
    for b in d.element.body.iterchildren():
        tag = b.tag.split("}")[1]
        if tag == "p":
            t = "".join(x.text or "" for x in b.iter() if x.tag.endswith("}t"))
            if t.strip():
                out.append(t)
        elif tag == "tbl":
            for r in b.iter():
                if r.tag.endswith("}tr"):
                    out.append(" | ".join("".join(x.text or "" for x in c.iter() if x.tag.endswith("}t"))
                                          for c in r if c.tag.endswith("}tc")))
    return out


def first_json(text: str):
    text = re.sub(r"\bNULL\b", "null", text)
    i = text.find("{")
    obj, _ = json.JSONDecoder().raw_decode(text, i)
    return obj


def main(src: str):
    root = Path(src)
    root = next(root.rglob("Клиенты")).parent
    OUT.mkdir(parents=True, exist_ok=True)

    clients = first_json("\n".join(doc_lines(root / "Клиенты" / "Клиенты список.docx")))["clients"]

    balances = []
    for line in doc_lines(root / "Баланс" / "Балансы счетов.docx"):
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 3 and parts[0].isdigit():
            balances.append({"clientId": int(parts[0]), "accountNumber": parts[1], "balance": f"{float(parts[2]):.2f}"})

    cp_lines = doc_lines(root / "Контрагенты" / "Контрагенты список.docx")
    links = []
    for line in cp_lines:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) == 2 and parts[0].isdigit():
            links.append({"clientId": int(parts[0]), "counterparty_id": parts[1]})
    counterparties = first_json("\n".join(cp_lines))["counterparties"]

    documents = []
    for f in sorted((root / "Документы").glob("Документы клиента *.docx")):
        cid = int(re.search(r"(\d{10})", f.name).group(1))
        for d in first_json("\n".join(doc_lines(f)))["documents"]:
            documents.append({"clientId": cid, **d})

    for name, data in [("clients", clients), ("balances", balances), ("counterparties", counterparties),
                       ("client_counterparties", links), ("documents", documents)]:
        (OUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"-> {OUT}: clients={len(clients)} balances={len(balances)} counterparties={len(counterparties)} "
          f"links={len(links)} documents={len(documents)}")


if __name__ == "__main__":
    main(sys.argv[1])
