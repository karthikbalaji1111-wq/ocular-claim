from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.:@-]{1,100}$")]
View = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000, pattern=r"^[^\x00]+$")]
PhotoData = Annotated[str, StringConstraints(min_length=4, max_length=5_592_408)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Message(Payload):
    id: Identifier
    role: Literal["claimant", "agent"]
    text: Text


class Photo(Payload):
    id: Identifier
    view: View
    media_type: Literal["image/jpeg", "image/png"]
    content_base64: PhotoData


class ClaimInput(Payload):
    external_claim_id: Identifier
    item_type: View
    messages: list[Message] = Field(min_length=1, max_length=20)
    photos: list[Photo] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def unique_ids(self):
        for collection in (self.messages, self.photos):
            if len({item.id for item in collection}) != len(collection):
                raise ValueError("Message and photo IDs must be unique within their lists")
        return self


class ImportClaim(ClaimInput):
    owner: Identifier
    history_flags: list[Identifier] = Field(default_factory=list, max_length=10)


AssessmentStatus = Literal["SUPPORTED", "MORE_EVIDENCE_REQUIRED", "MANUAL_REVIEW"]


class Disposition(Payload):
    decision: AssessmentStatus
    reason: Text
    expected_revision: int = Field(ge=0)
    expected_evidence_revision: int = Field(default=1, gt=0)
    human_only: bool = False
    device_match_confirmed: bool = False


class SupplementalEvidence(Payload):
    expected_evidence_revision: int = Field(gt=0)
    photos: list[Photo] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({photo.id for photo in self.photos}) != len(self.photos):
            raise ValueError("Photo IDs must be unique")
        return self


class EvidenceRevisionResult(Payload):
    evidence_revision: int


class IntakeResult(Payload):
    claim_id: str


class DispositionResult(Payload):
    event_id: str


class PhotoAccess(Payload):
    token: str
    expires_in: int


class Detection(Payload):
    photo_id: str
    damage_class: str
    bbox: tuple[float, float, float, float]
    confidence: float = Field(ge=0, le=1)
    model_version: str


class EvidenceReference(Payload):
    reason: str
    photo_ids: list[str]
    message_ids: list[str]


class ConversationFinding(Payload):
    item: str | None
    damage: str | None
    cause: str | None
    message_ids: list[str]


class PhotoFinding(Payload):
    photo_id: str
    view: str | None
    usable: bool
    issues: list[str]
    features: dict[str, float]


class VisualFinding(Payload):
    observation: Literal["LOCALIZED", "UNCERTAIN", "NOT_CONFIRMED"]
    missing_views: list[str]
    photo_ids: list[str]


class Assessment(Payload):
    status: AssessmentStatus
    reasons: list[EvidenceReference]
    missing_views: list[str]
    visual_findings: dict[str, VisualFinding]
    text_extraction_status: Literal["available", "unavailable"]
    conversation: ConversationFinding
    photos: list[PhotoFinding]
    detections: list[Detection]
    independent_review_flags: list[str]
    explanation: str | None
    explanation_status: Literal["validated", "unavailable"]
    mode: str
    versions: dict[str, str]
    rules_version: str
    rules_digest: str


class QueueEntry(Payload):
    id: UUID
    external_id: str
    item: str
    created_at: datetime
    job_status: Literal["queued", "running", "succeeded", "failed"]
    assessment_status: AssessmentStatus | None
    disposition: AssessmentStatus | None


class ReviewDecision(Payload):
    decision: AssessmentStatus
    reason: Text
    overrides: bool
    adjuster_id: str
    recorded_at: datetime


class ExportAssessment(Payload):
    status: AssessmentStatus
    reasons: list[EvidenceReference]
    versions: dict[str, str]
    rules_version: str
    rules_digest: str
    mode: Literal["demo", "real"]


class ReviewEvent(Payload):
    schema_version: Literal[1, 2]
    event_type: Literal["claim.evidence_review.recorded"]
    event_id: UUID
    external_claim_id: Identifier
    revision: int = Field(gt=0)
    review: ReviewDecision
    assessment: ExportAssessment | None
    tenant: str | None = None
    evidence_revision: int = Field(default=1, gt=0)
    analysis_status: Literal["completed", "unavailable"] = "completed"

    @model_validator(mode="after")
    def consistent_analysis(self):
        if self.schema_version == 2 and (not self.tenant or
                (self.analysis_status == "completed") != (self.assessment is not None)):
            raise ValueError("Version 2 requires a tenant and a consistent machine assessment status")
        return self

    def wire_payload(self):
        fields = {"tenant", "evidence_revision", "analysis_status"} if self.schema_version == 1 else set()
        return self.model_dump(mode="json", exclude=fields)
