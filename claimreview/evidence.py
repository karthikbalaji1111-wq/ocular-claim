import hashlib
from io import BytesIO

REASONS = {
    "UNSUPPORTED_REPORTED_DAMAGE": "The reported damage needs an adjuster with the appropriate expertise.",
    "REPORTED_DAMAGE_UNCLEAR": "The conversation does not identify a single supported damage type.",
    "CONVERSATION_EXTRACTION_INCOMPLETE": "Review the full conversation because one or more claimant messages could not be interpreted.",
    "REPORTED_ITEM_MISMATCH": "The reported item and the evidence requirements disagree.",
    "REQUIRED_VIEWS_MISSING": "One or more required views were missing, unusable, or unconfirmed.",
    "DAMAGE_LOCALIZED": "The highlighted region shows visual evidence of the reported damage.",
    "DETECTION_UNCERTAIN": "The detector found a possible region that requires an adjuster to inspect.",
    "DAMAGE_NOT_CONFIRMED": "The inspected photos did not provide a confident detection.",
}


def photo_quality(image, limits):
    from PIL import ImageFilter, ImageStat

    luminance = image.convert("L")
    contrast = ImageStat.Stat(luminance).stddev[0]
    detail = ImageStat.Stat(luminance.filter(ImageFilter.FIND_EDGES).crop(
        (1, 1, image.width - 1, image.height - 1))).mean[0]
    histogram = luminance.histogram()
    clipped = max(sum(histogram[:8]), sum(histogram[248:])) / (image.width * image.height)
    issues = []
    if min(image.size) < limits["minimum_edge"]:
        issues.append("LOW_RESOLUTION")
    if contrast < limits["minimum_contrast"]:
        issues.append("LOW_CONTRAST")
    if detail < limits["minimum_detail"]:
        issues.append("LOW_DETAIL")
    if clipped > limits["maximum_clipped_fraction"]:
        issues.append("EXPOSURE_CLIPPED")
    return issues, {"contrast": round(contrast, 3), "edge_detail": round(detail, 3),
                    "clipped_fraction": round(clipped, 3)}


def visual_findings(rules, photos, detections):
    usable_views = {photo["view"] for photo in photos if photo["usable"]}
    findings = {}
    for damage, rule in rules["damage"].items():
        missing = sorted(set(rule["required_views"]) - usable_views)
        boxes = [d for d in detections if d["damage_class"] == damage]
        strong = [d for d in boxes if d["confidence"] >= rule["support_score"]]
        uncertain = [d for d in boxes if d["confidence"] >= rule["uncertain_score"]]
        if strong:
            observation = "LOCALIZED"
        elif uncertain:
            observation = "UNCERTAIN"
        else:
            observation = "NOT_CONFIRMED"
        findings[damage] = {
            "observation": observation, "missing_views": missing,
            "photo_ids": sorted({box["photo_id"] for box in strong or uncertain}),
        }
    return findings


def assess(rules, item, conversation, photos, detections, *, text_complete=True):
    visual = visual_findings(rules, photos, detections)
    damage = conversation["damage"]
    rule = rules["damage"].get(damage)
    messages = conversation["message_ids"]
    inspected = sorted(photo["photo_id"] for photo in photos if photo["usable"])
    if not text_complete:
        status, reason, refs, missing = "MANUAL_REVIEW", "CONVERSATION_EXTRACTION_INCOMPLETE", inspected, []
    elif damage is None:
        status, reason, refs, missing = "MANUAL_REVIEW", "REPORTED_DAMAGE_UNCLEAR", [], []
    elif rule is None:
        status, reason, refs, missing = "MANUAL_REVIEW", "UNSUPPORTED_REPORTED_DAMAGE", [], []
    elif rule["item"] != item or conversation["item"] not in {None, item}:
        status, reason, refs, missing = "MANUAL_REVIEW", "REPORTED_ITEM_MISMATCH", [], []
    else:
        finding = visual[damage]
        missing = finding["missing_views"]
        refs = finding["photo_ids"] or inspected
        if missing:
            refs = sorted(photo["photo_id"] for photo in photos)
            status, reason = "MORE_EVIDENCE_REQUIRED", "REQUIRED_VIEWS_MISSING"
        elif finding["observation"] == "LOCALIZED":
            status, reason = "SUPPORTED", "DAMAGE_LOCALIZED"
        elif finding["observation"] == "UNCERTAIN":
            status, reason = "MANUAL_REVIEW", "DETECTION_UNCERTAIN"
        else:
            status, reason = "MANUAL_REVIEW", "DAMAGE_NOT_CONFIRMED"
    return {
        "status": status,
        "reasons": [{"reason": reason, "photo_ids": refs, "message_ids": messages}],
        "missing_views": missing, "visual_findings": visual,
    }


def validated_explanation(selection, finding):
    if not isinstance(selection, dict):
        return None
    for ref in finding["reasons"]:
        if selection == ref:
            photos = ", ".join("photo " + value for value in ref["photo_ids"])
            messages = ", ".join("message " + value for value in ref["message_ids"])
            sources = " · ".join(part for part in (photos, messages) if part)
            return REASONS[ref["reason"]] + (f" [{sources}]" if sources else "")
    return None


def analyze(claim, photos, store, models, rules, settings):
    from PIL import Image

    detections, findings = [], []
    for row in photos:
        version = row.get("object_version")
        data = store.get(row["storage_key"], version) if version else store.get(row["storage_key"])
        expected_digest = row.get("normalized_digest")
        if expected_digest and hashlib.sha256(data).hexdigest() != expected_digest:
            raise ValueError("Stored photo fails integrity verification")
        with Image.open(BytesIO(data)) as raw:
            image = raw.convert("RGB")
        issues, features = photo_quality(image, rules["quality"])
        view = models.view(image) if not issues else None
        if not issues:
            if view not in rules["views"]:
                issues.append("VIEW_UNCONFIRMED")
            elif row["submitted_view"] not in {"unknown", view}:
                issues.append("SUBMITTED_VIEW_MISMATCH")
        photo_id = row["upload_id"]
        findings.append({"photo_id": photo_id, "view": view, "usable": not issues,
                         "issues": issues, "features": features})
        if issues:
            continue
        for damage, box, confidence in models.detect(image):
            rule = rules["damage"].get(damage)
            if (rule and view in rule["detection_views"] and confidence >= rule["uncertain_score"]
                    and confidence <= 1 and len(box) == 4
                    and 0 <= box[0] < box[2] <= image.width
                    and 0 <= box[1] < box[3] <= image.height):
                detections.append({"photo_id": photo_id, "damage_class": damage, "bbox": box,
                                   "confidence": confidence, "model_version": settings.versions["detector"]})
    conversation, text_status = models.extract(claim["messages"], sorted(rules["damage"]))
    result = assess(rules, claim["item"], conversation, findings, detections, text_complete=text_status)
    try:
        explanation = validated_explanation(models.explain(result), result) if text_status else None
    except Exception:
        explanation = None
    result.update(
        conversation=conversation, photos=findings, detections=detections,
        independent_review_flags=claim["history_flags"], explanation=explanation,
        explanation_status="validated" if explanation else "unavailable",
        text_extraction_status="available" if text_status else "unavailable",
        mode=settings.mode, versions=settings.versions, rules_version=rules["version"],
        rules_digest=rules["digest"],
    )
    return result
