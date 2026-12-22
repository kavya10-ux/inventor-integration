"""English display names for CAD (Inventor) properties.

Many company templates name their custom properties in Spanish
("Descripción", "Nombre Archivo", "Peso"...). The UI shows an English
label for them; the ORIGINAL name is still what is stored, mapped and
sent - this is display only (the original is shown as a tooltip).

Unknown names are translated word by word when every word is known
("Fecha Cambio Estado" -> "Status change date"), otherwise shown as-is.
Add company-specific names to LABELS.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.strip().lower())


# Whole-name translations (keys are normalised: lower case, no accents).
LABELS = {
    "descripcion": "Description",
    "nombre archivo": "File name",
    "nombre de archivo": "File name",
    "archivos cnc asociados": "Associated CNC files",
    "escala de hoja": "Sheet scale",
    "fecha cambio estado": "Status change date",
    "fecha de cambio de estado": "Status change date",
    "hoja actual": "Current sheet",
    "hojas totales": "Total sheets",
    "tamano hoja": "Sheet size",
    "tamano de hoja": "Sheet size",
    "materia prima": "Raw material",
    "material": "Material",
    "peso": "Weight",
    "masa": "Mass",
    "ubicacion": "Location",
    "revision": "Revision",
    "version": "Version",
    "proyecto": "Project",
    "proveedor": "Vendor",
    "fabricante": "Manufacturer",
    "estado": "Status",
    "cantidad": "Quantity",
    "codigo": "Code",
    "numero de pieza": "Part number",
    "numero de parte": "Part number",
    "referencia": "Reference",
    "denominacion": "Designation",
    "designacion": "Designation",
    "dibujado por": "Drawn by",
    "disenado por": "Designed by",
    "revisado por": "Checked by",
    "aprobado por": "Approved by",
    "fecha de aprobacion": "Approval date",
    "fecha": "Date",
    "autor": "Author",
    "comentarios": "Comments",
    "observaciones": "Remarks",
    "notas": "Notes",
    "acabado": "Finish",
    "tratamiento": "Treatment",
    "tratamiento termico": "Heat treatment",
    "tratamiento superficial": "Surface treatment",
    "color": "Color",
    "costo": "Cost",
    "coste": "Cost",
    "precio": "Price",
    "unidad de medida": "Unit of measure",
    "norma": "Standard",
    "dimensiones": "Dimensions",
    "longitud": "Length",
    "ancho": "Width",
    "alto": "Height",
    "altura": "Height",
    "espesor": "Thickness",
    "diametro": "Diameter",
    "volumen": "Volume",
    "densidad": "Density",
    "area": "Area",
    "superficie": "Surface area",
    "marca": "Brand",
    "modelo": "Model",
    "categoria": "Category",
    "tipo": "Type",
    "familia": "Family",
    "cliente": "Customer",
    "pedido": "Order",
    "lote": "Batch",
    "almacen": "Warehouse",
    "tolerancia": "Tolerance",
    "proceso": "Process",
    "operacion": "Operation",
    "maquina": "Machine",
    "plano": "Drawing",
    "numero de plano": "Drawing number",
    "nombre": "Name",
    "titulo": "Title",
    "empresa": "Company",
    "departamento": "Department",
}

# Word vocabulary for the word-by-word fallback.
WORDS = {
    "fecha": "date", "cambio": "change", "estado": "status", "hoja": "sheet", "hojas": "sheets",
    "actual": "current", "totales": "total", "total": "total", "tamano": "size", "escala": "scale",
    "archivo": "file", "archivos": "files", "nombre": "name", "asociados": "associated",
    "asociado": "associated", "numero": "number", "pieza": "part", "parte": "part", "plano": "drawing",
    "materia": "material", "prima": "raw", "material": "material", "peso": "weight", "codigo": "code",
    "proveedor": "vendor", "fabricante": "manufacturer", "revision": "revision", "version": "version",
    "creacion": "creation", "modificacion": "modification", "ultima": "last", "ultimo": "last",
    "precio": "price", "costo": "cost", "coste": "cost", "unitario": "unit", "unidad": "unit",
    "medida": "measure", "longitud": "length", "ancho": "width", "alto": "height", "espesor": "thickness",
    "diametro": "diameter", "interior": "inner", "exterior": "outer", "tipo": "type", "cliente": "customer",
    "proyecto": "project", "descripcion": "description", "corta": "short", "larga": "long",
    "tratamiento": "treatment", "superficial": "surface", "termico": "heat", "acabado": "finish",
    "cnc": "CNC", "sw": "SW", "id": "ID", "ref": "ref", "referencia": "reference",
}
_SKIP = {"de", "del", "la", "el", "los", "las", "y", "en", "por"}


def _word_fallback(norm: str):
    parts = norm.replace("_", " ").replace("-", " ").split()
    if not parts:
        return None
    # "X de Y" reads "Y X" in English ("escala de hoja" -> "sheet scale").
    if " de " in f" {norm} ":
        left, right = norm.split(" de ", 1)
        lt, rt = _word_fallback(left), _word_fallback(right)
        if lt and rt:
            return f"{rt} {lt.lower()}"
    words = [w for w in parts if w not in _SKIP]
    if not words or not all(w in WORDS for w in words):
        return None
    english = [WORDS[w] for w in words]
    # Spanish adjectives follow the noun: "materia prima" -> "raw material",
    # "fecha cambio estado" -> "status change date".
    english.reverse()
    text = " ".join(english)
    return text[:1].upper() + text[1:]


@lru_cache(maxsize=2048)
def english_label(name: str) -> str:
    """English display label for a custom-property name (or the name itself)."""
    norm = _norm(name)
    if not norm:
        return name
    if norm in LABELS:
        return LABELS[norm]
    guess = _word_fallback(norm)
    return guess or name


def is_translated(name: str) -> bool:
    return english_label(name) != name


def display_value(value: str) -> str:
    """Values that are unresolved CAD property links ($PRP:"...") only
    have a meaning on a drawing sheet - show that instead of the code."""
    text = (value or "").strip()
    m = re.match(r'^\$PRPS?(?:HEET)?:\s*"?([^"]+)"?$', text, re.IGNORECASE)
    if m:
        return f"(drawing link: {m.group(1)})"
    return text
