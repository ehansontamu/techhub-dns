import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "sonner";

import { shippingApi } from "../../api/shipping";
import type { ShippingQueueOrder } from "../../api/shipping";
import { extractApiErrorMessage } from "../../utils/apiErrors";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../ui/dialog";

export function ClearPackingPlanDialog({ order, onClose, onCleared }: {
    order: ShippingQueueOrder; onClose: () => void; onCleared: (orderIds: string[]) => Promise<void>;
}) {
    const orderId = order.shipment_order_id ?? order.id;
    const query = useQuery({
        queryKey: ["shipping-plan-to-clear", orderId, order.shipment_id], queryFn: () => shippingApi.workspace(orderId),
        staleTime: 0, gcTime: 0, refetchOnWindowFocus: false,
    });
    const shipment = query.data?.shipment;
    const allowed = !!shipment && shipment.id === order.shipment_id && ["draft", "rejected"].includes(shipment.status)
        && !shipment.master_tracking_number && !shipment.packages.length;
    const clear = useMutation({
        mutationFn: () => shippingApi.releasePacking(orderId, shipment!.id, shipment!.revision),
        onSuccess: async result => { await onCleared(result.order_ids); toast.success("Packing plan cleared. Choose the orders you want to pack."); onClose(); },
        onError: (error: unknown) => { toast.error(extractApiErrorMessage(error, "Could not clear the packing plan. Refresh and try again.")); void query.refetch(); },
    });
    return <Dialog open onOpenChange={open => { if (!open && !clear.isPending) onClose(); }}><DialogContent>
        <DialogHeader><DialogTitle>Clear this packing plan?</DialogTitle>
            <DialogDescription>This returns every order in this plan to order selection and clears its saved boxes, recipient selection and price. You will pack the new selection again. QA status stays unchanged. This does not cancel a FedEx shipment.</DialogDescription></DialogHeader>
        {query.isPending && <p>Loading packing plan…</p>}
        {query.isError && <p role="alert">Could not load this packing plan. <Button variant="outline" onClick={() => void query.refetch()}>Retry plan</Button></p>}
        {query.data && <div className="space-y-2 text-sm"><p className="font-medium">All {query.data.orders.length} order(s) in this plan:</p>
            <ul className="max-h-48 list-disc overflow-y-auto pl-5">{query.data.orders.map(member => <li key={member.id}>{member.order_number}</li>)}</ul>
            {!allowed && <p role="alert">This plan changed or shipment creation has started. Refresh the queue before continuing.</p>}
        </div>}
        <DialogFooter><Button variant="outline" disabled={clear.isPending} onClick={onClose}>Keep packing plan</Button>
            <Button disabled={!allowed || clear.isPending || query.isFetching} onClick={() => clear.mutate()}>{clear.isPending ? "Clearing plan…" : "Clear packing plan"}</Button></DialogFooter>
    </DialogContent></Dialog>;
}
