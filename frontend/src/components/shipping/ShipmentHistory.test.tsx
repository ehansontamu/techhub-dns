import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { shippingApi } from "../../api/shipping";
import type { ShipmentHistory as History } from "../../api/shipping";
import { ShipmentHistory } from "./ShipmentHistory";

vi.mock("../../api/shipping", () => ({ shippingApi: { history: vi.fn() } }));
const data: History = { page: 1, page_size: 25, total: 26, shipments: [{
    id: "shipment", order_id: "primary", orders: [{ id: "primary", order_number: "TH-EX-1" }, { id: "member", order_number: "TH-EX-2" }],
    status: "created", environment: "sandbox", created_at: "2026-12-02T15:00:00Z", updated_at: "2026-12-02T15:00:00Z",
    recipient_name: "Example Receiver", city: "Galveston", state: "TX", service_type: "FEDEX_GROUND", estimated_cost: "12.34", currency: "USD", package_count: 2, master_tracking_number: "MOCK-TRACKING",
}] };
const clients: QueryClient[] = [];
function open() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } }); clients.push(client);
    render(<QueryClientProvider client={client}><MemoryRouter><ShipmentHistory /></MemoryRouter></QueryClientProvider>);
    const user = userEvent.setup();
    return { click: (...args: Parameters<typeof user.click>) => act(async () => { await user.click(...args); }),
        type: (...args: Parameters<typeof user.type>) => act(async () => { await user.type(...args); }) };
}
beforeEach(() => { vi.resetAllMocks(); vi.mocked(shippingApi.history).mockResolvedValue(data); });
afterEach(() => { cleanup(); clients.splice(0).forEach(client => client.clear()); });

it("shows one row per batch with tracking, quote and reopen link", async () => {
    open(); await screen.findByText("TH-EX-1 · TH-EX-2");
    expect(screen.getByText("MOCK-TRACKING")).toBeInTheDocument();
    expect(screen.getByText("USD 12.34")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open shipment / labels" })).toHaveAttribute("href", "/shipping/orders/primary?from=history");
});

it("paginates and resets to the first page when searching", async () => {
    const user = open(); await screen.findByText("TH-EX-1 · TH-EX-2");
    await user.click(screen.getByRole("button", { name: "Next shipments" }));
    await waitFor(() => expect(shippingApi.history).toHaveBeenCalledWith(2, ""));
    await user.type(screen.getByLabelText("Search shipment history"), "TH-EX-2");
    await waitFor(() => expect(shippingApi.history).toHaveBeenCalledWith(1, "TH-EX-2"));
});

it("offers retry and an empty state", async () => {
    vi.mocked(shippingApi.history).mockRejectedValueOnce(new Error("offline")).mockResolvedValue({ ...data, total: 0, shipments: [] });
    const user = open(); await user.click(await screen.findByRole("button", { name: "Retry history" }));
    expect(await screen.findByText("No saved shipments yet.")).toBeInTheDocument();
});


it("calls an unfinished shipment a packing plan", async () => {
    vi.mocked(shippingApi.history).mockResolvedValue({ ...data, shipments: [{ ...data.shipments[0], status: "draft" }] });
    open(); await screen.findByText("Packing plan", { exact: true });
    expect(screen.getByRole("link", { name: "Continue packing" })).toBeInTheDocument();
    expect(screen.queryByText(/draft/i)).not.toBeInTheDocument();
});
