"""Cross-channel comparison. Differences are recorded as anomalies, never resolved
silently: the selected view still prefers GSE, and both versions stay stored."""

VALUE_TOLERANCE = 1e-3  # GSE writes six decimals; Pipeworx relays floats


def _index(values):
    return {(v["block"], v["b3"]): v for v in values}


def compare_actual(gse, pipeworx):
    """Return a list of differences between two normalised actual records."""
    issues = []
    if gse["slot"] != pipeworx["slot"]:
        issues.append({"field": "slot", "gse": gse["slot"], "pipeworx": pipeworx["slot"]})
    if gse.get("export_time") != pipeworx.get("export_time"):
        issues.append({"field": "export_time", "gse": gse.get("export_time"), "pipeworx": pipeworx.get("export_time")})
    a, b = _index(gse["values"]), _index(pipeworx["values"])
    for key in sorted(a.keys() | b.keys()):
        if key not in a or key not in b:
            issues.append({"field": "missing", "series": list(key), "in_gse": key in a, "in_pipeworx": key in b})
            continue
        if abs(a[key]["value"] - b[key]["value"]) > VALUE_TOLERANCE:
            issues.append({"field": "value", "series": list(key), "gse": a[key]["value"], "pipeworx": b[key]["value"]})
        if a[key]["quality"] != b[key]["quality"]:
            issues.append({"field": "quality", "series": list(key), "gse": a[key]["quality"], "pipeworx": b[key]["quality"]})
        for field in ("el", "interval"):
            if a[key][field] != b[key][field]:
                issues.append({"field": field, "series": list(key), "gse": a[key][field], "pipeworx": b[key][field]})
    return issues


def compare_forecast(gse, pipeworx):
    issues = []
    for label in sorted(gse["rows"].keys() | pipeworx["rows"].keys()):
        if label not in gse["rows"] or label not in pipeworx["rows"]:
            issues.append({"field": "missing_row", "row": label})
            continue
        for hour, (x, y) in enumerate(zip(gse["rows"][label], pipeworx["rows"][label]), 1):
            if abs(x - y) > VALUE_TOLERANCE:
                issues.append({"field": "value", "row": label, "hour": hour, "gse": x, "pipeworx": y})
        if abs(gse["daily"][label] - pipeworx["daily"][label]) > VALUE_TOLERANCE:
            issues.append({"field": "daily", "row": label, "gse": gse["daily"][label], "pipeworx": pipeworx["daily"][label]})
    return issues


def unit_note(pipeworx_record):
    """GSE files state no unit; Pipeworx asserts one. Recorded as a claim to verify."""
    claimed = pipeworx_record.get("claimed_unit", "")
    return {"field": "unit", "gse": "not stated in source file", "pipeworx_claim": claimed} if claimed else None
