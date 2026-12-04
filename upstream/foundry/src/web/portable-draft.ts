// SPDX-License-Identifier: Apache-2.0
import { createContext, useContext } from "react";

// Supplied by the local site at request time when the owner uses --draft-model.
export const PortableDraftContext = createContext<string | undefined>(undefined);

export function usePortableDraftModel() {
  return useContext(PortableDraftContext);
}
