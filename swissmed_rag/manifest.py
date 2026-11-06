"""Parse the AIPS download manifest (MedicinalDocumentsBundles XML).

The XML contains no document text, only links. One Doc is yielded per
AttachedDocument that has an HTML reference.
"""
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

NS = "{https://simisinfo.refdata.ch/MedicinalDocuments/1.0/}"


@dataclass
class Doc:
    url: str  # HTML url, unique key
    pdf_url: str | None
    doc_type: str  # SmPC | PIL | PL
    domain: str  # Human | Veterinary
    language: str  # language of this attached document
    main_language: str
    description: str
    period_start: str
    bundle_date: str
    holder: str
    auth_ids: list[str] = field(default_factory=list)


def parse_manifest(path, domains=("Human",), types=("SmPC",)):
    """Yield Docs from the manifest, filtered by domain and document type."""
    generated_on = None
    for event, e in ET.iterparse(path, events=("start", "end")):
        if event == "start":
            if e.tag == NS + "MedicinalDocumentsBundles":
                generated_on = e.get("generatedOn")
            continue
        if e.tag != NS + "MedicinalDocumentsBundle":
            continue
        domain = e.findtext(NS + "Domain")
        dtype = e.findtext(NS + "Type")
        if domain in domains and dtype in types:
            ids = [i.text.strip() for i in e.findall(f"{NS}RegulatedAuthorization/{NS}Identifier") if i.text]
            holder = e.findtext(f"{NS}Holder/{NS}Name") or ""
            for att in e.findall(NS + "AttachedDocument"):
                refs = {r.findtext(NS + "ContentType"): r.findtext(NS + "Url")
                        for r in att.findall(NS + "DocumentReference")}
                if not refs.get("text/html"):
                    continue
                yield Doc(
                    url=refs["text/html"],
                    pdf_url=refs.get("application/pdf"),
                    doc_type=dtype,
                    domain=domain,
                    language=att.findtext(NS + "Language"),
                    main_language=e.findtext(NS + "Language"),
                    description=att.findtext(NS + "Description") or "",
                    period_start=att.findtext(f"{NS}Period/{NS}Start") or "",
                    bundle_date=e.findtext(NS + "Date") or "",
                    holder=holder,
                    auth_ids=ids,
                )
        e.clear()
    return generated_on
