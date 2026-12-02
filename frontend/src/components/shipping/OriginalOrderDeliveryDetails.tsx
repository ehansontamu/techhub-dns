import { Link } from "react-router-dom";

import type { ShippingOrderReference } from "../../api/shipping";

export function OriginalOrderDeliveryDetails({ orders, compact = false }: { orders: ShippingOrderReference[]; compact?: boolean }) {
    return <section aria-label={compact ? `Delivery details for ${orders[0]?.order_number ?? "order"}` : "Original order delivery details"} className={compact ? "min-w-0 text-sm" : "min-w-0 space-y-3 rounded-lg border border-border bg-background p-4"}>
        {!compact && <h3 className="font-semibold">Original order delivery details</h3>}
        <div className={compact ? "space-y-2" : "max-h-[32rem] space-y-3 overflow-y-auto pr-1"} tabIndex={compact ? undefined : 0}>
        {orders.map(order => {
            const details = order.delivery_details;
            const address = details?.address;
            const cityLine = address ? [address.city, address.state, address.postal_code].filter(Boolean).join(" ") : "";
            return <article key={order.id} aria-label={`Original delivery for ${order.order_number}`} className={compact ? "min-w-0 space-y-1 break-words" : "min-w-0 space-y-1 break-words rounded-lg border border-border p-3 text-sm"}>
                {!compact && <p className="font-semibold">{order.order_number}</p>}
                <p><span className="text-muted-foreground">Location: </span>{details?.location || "Not listed on order"}</p>
                {!compact && details?.recipient_name && <p>{details.recipient_name}</p>}
                {compact && address && <p className="text-muted-foreground">{[address.company !== details?.location ? address.company : "", address.address1, address.address2 !== details?.location ? address.address2 : "", cityLine, /^(US|USA|United States(?: of America)?)$/i.test(address.country) ? "" : address.country].filter(Boolean).join(", ")}</p>}
                {!compact && address && <address className="space-y-1 whitespace-pre-line not-italic">
                    {address.company && address.company !== details?.location && <p>{address.company}</p>}
                    {address.address1 && <p>{address.address1}</p>}
                    {address.address2 && address.address2 !== details?.location && <p>{address.address2}</p>}
                    {cityLine && <p>{cityLine}</p>}
                    {address.country && <p>{address.country}</p>}
                </address>}
                {!address?.address1 && !address?.address2 && !cityLine && <p className="text-muted-foreground">Delivery address not listed on order.</p>}
                <Link className="inline-block pt-1 underline" to={`/orders/${order.id}`} target="_blank" rel="noopener noreferrer">Open original order details</Link>
            </article>;
        })}
        </div>
    </section>;
}
