"""Fill the iProperties of an Inventor file with realistic TEST values.

Use it on a COPY of a part / assembly (or a brand-new test file), never on a
real design. It needs no Inventor window: it edits the file through Inventor
Apprentice, the same COM API family the connector reads with. Close the file in
Inventor first.

    python dev/populate_test_props.py <file.ipt|.iam> --part-number TST-1210 --profile sheetmetal --yes

Profiles: assembly | sheetmetal | purchased | fastener
Before writing, the file is copied to <file>.propbak (the script refuses to run
when that backup already exists, so the first backup is never overwritten).

Properties Inventor computes itself (Mass, Volume, SurfaceArea, Density, Flat
Pattern *, Last Updated With ...) cannot be written: give the part a real material
and use Update on iProperties > Physical in Inventor for those.
Each property is set independently; the script prints OK / skipped / FAILED for
every one so you can see what Inventor accepted.
"""
from __future__ import annotations

import argparse
import datetime
import os
import shutil
import sys

import pythoncom
import win32com.client

SUMMARY = "Inventor Summary Information"
DOCSUM = "Inventor Document Summary Information"
TRACK = "Design Tracking Properties"
CUSTOM = "Inventor User Defined Properties"


def d(y, m, day):
    # Noon, not midnight: Inventor stores dates in UTC, so a local midnight reads back as the
    # previous day east of UTC (seen in IST, UTC+5:30). Noon keeps the same date everywhere.
    return datetime.datetime(y, m, day, 12, 0)


# (set, property) -> value, common to every profile. Names are Inventor's own.
BASE = {
    (SUMMARY, "Author"): "D. Kumar",
    (SUMMARY, "Keywords"): "odoo sync test",
    (SUMMARY, "Comments"): "Sync test model, not for production",
    (DOCSUM, "Category"): "Brewing Equipment",
    (DOCSUM, "Manager"): "R. Shah",
    (DOCSUM, "Company"): "Test Company Ltd",
    (TRACK, "Project"): "PRJ-2026-014",
    (TRACK, "Cost Center"): "CC-ENG-120",
    (TRACK, "Checked By"): "K. Desai",
    (TRACK, "Date Checked"): d(2026, 12, 10),
    (TRACK, "Engr Approved By"): "M. Rao",
    (TRACK, "Engr Date Approved"): d(2026, 12, 12),
    (TRACK, "Mfg Approved By"): "S. Iyer",
    (TRACK, "Mfg Date Approved"): d(2026, 12, 15),
    (TRACK, "User Status"): "Released for test",
    (TRACK, "Design Status"): 3,                      # 1 WIP, 2 Pending, 3 Released
    (TRACK, "Designer"): "D. Kumar",
    (TRACK, "Engineer"): "M. Rao",
    (TRACK, "Authority"): "Engineering",
    (TRACK, "Manufacturer"): "Test Company Ltd",
}

# Per-profile values (override BASE). Unset keys are left alone.
PROFILES = {
    "assembly": {
        (SUMMARY, "Title"): "Brew stand test assembly",
        (SUMMARY, "Subject"): "Odoo sync test",
        (SUMMARY, "Revision Number"): "B",
        (TRACK, "Description"): "Brew stand, 3-vessel, test build",
        (TRACK, "Cost"): 1450.00,
        (TRACK, "Stock Number"): "100-1000",
        (CUSTOM, "UnitOfMeasure"): "Units",
        (CUSTOM, "Process 1"): "Assembly",
        (CUSTOM, "Time 1"): "90",
    },
    "sheetmetal": {
        (SUMMARY, "Title"): "Pump plate",
        (SUMMARY, "Subject"): "Odoo sync test",
        (SUMMARY, "Revision Number"): "A",
        (SUMMARY, "Comments"): "Deburr all edges",
        (DOCSUM, "Category"): "Sheet Metal Parts",
        (TRACK, "Description"): "Pump mounting plate, 3 mm stainless",
        (TRACK, "Material"): "Stainless Steel",
        (TRACK, "Vendor"): "LaserCut Works",
        (TRACK, "Cost"): 38.50,
        (TRACK, "Stock Number"): "200-1210",
        (TRACK, "Size Designation"): "3 mm",
        (CUSTOM, "UnitOfMeasure"): "Units",
        (CUSTOM, "Raw Material"): "SS304 SHEET 3MM - RM3003",
        (CUSTOM, "Raw Qty"): "0.12",
        (CUSTOM, "Process 1"): "Laser cutting",
        (CUSTOM, "Time 1"): "6",
        (CUSTOM, "Process 2"): "Bending",
        (CUSTOM, "Time 2"): "4",
    },
    "purchased": {
        (SUMMARY, "Title"): "Pump 12 V",
        (SUMMARY, "Subject"): "Odoo sync test",
        (SUMMARY, "Revision Number"): "1",
        (SUMMARY, "Comments"): "Food-grade seals",
        (DOCSUM, "Category"): "Purchased Parts",
        (TRACK, "Description"): "Centrifugal pump, 12 V, food grade",
        (TRACK, "Material"): "Stainless Steel",
        (TRACK, "Vendor"): "Acme Pumps Supply",
        (TRACK, "Cost"): 189.00,
        (TRACK, "Stock Number"): "300-2001",
        (TRACK, "Manufacturer"): "Acme Pumps",
        (TRACK, "Catalog Web Link"): "https://example.com/pumps/2001",
        (TRACK, "Standard"): "IEC 60034",
        (TRACK, "Standards Organization"): "IEC",
        (TRACK, "Standard Revision"): "2022",
        (TRACK, "Size Designation"): "12 V",
        (TRACK, "Authority"): "Purchasing",
        (CUSTOM, "UnitOfMeasure"): "Units",
    },
    "fastener": {
        (SUMMARY, "Title"): "Socket head cap screw",
        (DOCSUM, "Category"): "Fasteners",
        (TRACK, "Description"): "Socket head cap screw M6 x 16",
        (TRACK, "Material"): "Stainless Steel",
        (TRACK, "Vendor"): "Bolt & Nut Supply",
        (TRACK, "Cost"): 0.12,
        (TRACK, "Stock Number"): "400-0616",
        (TRACK, "Manufacturer"): "Bolt & Nut",
        (TRACK, "Catalog Web Link"): "https://example.com/iso4762-m6x16",
        (TRACK, "Standard"): "ISO 4762",
        (TRACK, "Standards Organization"): "ISO",
        (TRACK, "Standard Revision"): "2004",
        (TRACK, "Size Designation"): "M6 x 16",
        (TRACK, "Design Status"): 1,                  # work in progress, on purpose
        (CUSTOM, "UnitOfMeasure"): "Units",
        # Revision Number is left EMPTY on purpose (empty-value case).
    },
}


def set_property(doc_sets, set_name, prop_name, value):
    try:
        pset = doc_sets.Item(set_name)
    except Exception:
        return "skipped (set not found)"
    try:
        prop = pset.Item(prop_name)
    except Exception:
        if set_name != CUSTOM:
            return "skipped (property not present on this file type)"
        try:
            pset.Add(value, prop_name)
            return "OK (added)"
        except Exception as exc:
            return f"FAILED to add: {exc}"
    try:
        prop.Value = value
        return "OK"
    except Exception as exc:
        return f"FAILED: {exc}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--part-number", required=True)
    ap.add_argument("--profile", required=True, choices=sorted(PROFILES))
    ap.add_argument("--description", help="override the profile's description")
    ap.add_argument("--yes", action="store_true", help="confirm that FILE is a test copy")
    args = ap.parse_args()

    path = os.path.abspath(args.file)
    if not os.path.isfile(path) or not path.lower().endswith((".ipt", ".iam")):
        print("Give an existing .ipt or .iam file."); return 2
    if not args.yes:
        print(f"This WRITES iProperties into:\n  {path}\nRun again with --yes if this is a test copy."); return 2
    backup = path + ".propbak"
    if os.path.exists(backup):
        print(f"Backup already exists ({backup}); move it away first so it is not overwritten."); return 2
    shutil.copy2(path, backup)
    print(f"Backup written: {backup}")

    values = dict(BASE)
    values.update(PROFILES[args.profile])
    values[(TRACK, "Part Number")] = args.part_number
    if args.description:
        values[(TRACK, "Description")] = args.description

    pythoncom.CoInitialize()
    app = win32com.client.dynamic.Dispatch("Inventor.ApprenticeServer")
    doc = app.Open(path)
    failed = 0
    try:
        sets = doc.PropertySets
        for (set_name, prop), value in values.items():
            result = set_property(sets, set_name, prop, value)
            failed += result.startswith("FAILED")
            print(f"  {prop:22s} {result}")
        sets.FlushToFile()
    finally:
        doc.Close()
    print(f"\nDone: {len(values)} properties attempted, {failed} failed. Re-open the file in Inventor to check.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
