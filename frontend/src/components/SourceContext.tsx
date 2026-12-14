import { createContext, useContext } from "react";
import type { QuoteOut } from "../api/types";

/** Opens the source drawer for a quote. Pages call this; App owns the drawer. */
export const SourceContext = createContext<(quote: QuoteOut) => void>(() => undefined);

export const useOpenSource = () => useContext(SourceContext);
