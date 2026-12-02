export function shippingStatusLabel(status: string) {
    return ({
        draft: "Packing plan", rejected: "Needs correction", creating: "Creating", processing_response: "Processing labels",
        finalizing: "Processing labels", created: "Labels created", needs_review: "Needs review",
    }[status] ?? status.replace(/_/g, " "));
}
