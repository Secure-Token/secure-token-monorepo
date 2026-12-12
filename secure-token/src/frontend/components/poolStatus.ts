/** Maps Pool claim/integration statuses onto the existing badge styles. */
export function statusBadgeClass(status: string): string {
  const s = status.toUpperCase();
  if (["SETTLED", "AUTO_APPROVED", "MANUALLY_APPROVED", "APPEAL_CHANGED", "ACTIVE", "DELIVERED", "VERIFIED"].includes(s)) return "badge ok";
  if (["REJECTED", "WITHHELD", "SETTLEMENT_BLOCKED", "REVOKED", "DELIVERY_FAILED"].includes(s)) return "badge err";
  if (["SUBMITTED", "SETTLEMENT_PENDING", "EVIDENCE_VALIDATING"].includes(s)) return "badge accent";
  return "badge warn";
}
