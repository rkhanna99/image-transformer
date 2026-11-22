export interface AddressLookupState {
  sourceId: string;
  address: string;
  status: "pending" | "resolved" | "error";
  message?: string;
}
