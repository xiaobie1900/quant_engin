import { createContext, useContext, useEffect, useRef } from "react";

/** 视图是否为当前激活视图。保活(keep-alive)渲染下，非激活视图仍挂载但 display:none。 */
export const ViewActiveContext = createContext<boolean>(true);
export const useViewActive = () => useContext(ViewActiveContext);

/**
 * 每次视图从「非激活 → 激活」(含首次挂载即激活)时触发回调，
 * 对应旧版各视图的 onXxxActivated()。回调用 ref 持有，无需 useCallback。
 */
export function useOnActivated(cb: () => void) {
  const active = useViewActive();
  const ref = useRef(cb);
  ref.current = cb;
  useEffect(() => {
    if (active) ref.current();
  }, [active]);
}
