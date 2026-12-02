import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";

import { shippingApi } from "../../api/shipping";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { Input } from "../ui/input";

const statusLabel = (value: string) => ({
    draft: "Draft", rejected: "Rejected", creating: "Creating", processing_response: "Processing labels",
    finalizing: "Processing labels", created: "Labels created", needs_review: "Needs review",
}[value] ?? value.replace(/_/g, " "));

function dateLabel(value: string | null) {
    if (!value) return "—";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

export function ShipmentHistory() {
    const [search, setSearch] = useState("");
    const [filter, setFilter] = useState("");
    const [page, setPage] = useState(1);
    useEffect(() => {
        const timer = window.setTimeout(() => { setFilter(search.trim()); setPage(1); }, 300);
        return () => window.clearTimeout(timer);
    }, [search]);
    const query = useQuery({ queryKey: ["shipping-history", page, filter], queryFn: () => shippingApi.history(page, filter), refetchInterval: 15000 });
    const data = query.data;
    const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
    return <section className="space-y-4 rounded-xl border border-border bg-card p-5">
        <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold">Saved shipments</h2>
            <Button variant="outline" disabled={query.isFetching} onClick={() => void query.refetch()}>Refresh history</Button></div>
        <p className="text-sm text-muted-foreground">Drafts, shipment attempts and saved labels remain available after orders leave the ready queue. Open a shipment to continue packing or download and reprint its saved labels.</p>
        <Input aria-label="Search shipment history" maxLength={100} placeholder="Search order number or master tracking…" value={search} onChange={e => setSearch(e.target.value)} className="max-w-md" />
        {query.isPending && <p>Loading shipment history…</p>}
        {query.isError && <p role="alert">Could not load shipment history. <Button variant="outline" onClick={() => void query.refetch()}>Retry history</Button></p>}
        {data && <>
            <p className="text-sm text-muted-foreground">{data.total} shipment{data.total === 1 ? "" : "s"} · Page {page} of {pages}</p>
            {!data.shipments.length && <p>{filter ? "No shipments match your search." : "No saved shipments yet."}</p>}
            {data.shipments.map(shipment => <article key={shipment.id} className="space-y-3 rounded-lg border border-border p-4">
                <div className="flex flex-wrap items-start justify-between gap-3"><div>
                    <h3 className="font-semibold">{shipment.orders.map(order => order.order_number).join(" · ")}</h3>
                    <p className="text-sm">{[shipment.recipient_name, shipment.city, shipment.state].filter(Boolean).join(" · ")}</p>
                </div><Badge variant={shipment.status === "created" ? "success" : ["needs_review", "rejected"].includes(shipment.status) ? "warning" : "outline"}>{statusLabel(shipment.status)}</Badge></div>
                <dl className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
                    <div><dt className="text-muted-foreground">Saved</dt><dd>{dateLabel(shipment.created_at)}</dd></div>
                    <div><dt className="text-muted-foreground">Packages</dt><dd>{shipment.package_count}</dd></div>
                    <div><dt className="text-muted-foreground">Quoted estimate</dt><dd>{shipment.estimated_cost && shipment.currency ? `${shipment.currency} ${Number(shipment.estimated_cost).toFixed(2)}` : "Not quoted"}</dd></div>
                    <div><dt className="text-muted-foreground">Master tracking</dt><dd className="break-all">{shipment.master_tracking_number || "Not created"}</dd></div>
                    <div><dt className="text-muted-foreground">Service</dt><dd>{shipment.service_type?.replace(/_/g, " ") || "—"}</dd></div>
                    <div><dt className="text-muted-foreground">Environment</dt><dd>{shipment.environment || "Not submitted"}</dd></div>
                </dl>
                <Button asChild variant="outline"><Link to={`/shipping/orders/${shipment.order_id}?from=history`}>{["draft", "rejected"].includes(shipment.status) ? "Open draft" : "Open shipment / labels"}</Link></Button>
            </article>)}
            <div className="flex items-center justify-between gap-3"><Button variant="outline" disabled={page <= 1 || query.isFetching} onClick={() => setPage(value => value - 1)}>Previous shipments</Button>
                <Button variant="outline" disabled={page >= pages || query.isFetching} onClick={() => setPage(value => value + 1)}>Next shipments</Button></div>
        </>}
    </section>;
}
