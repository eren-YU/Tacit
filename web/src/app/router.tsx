import {
  createContext,
  forwardRef,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type AnchorHTMLAttributes,
  type MouseEvent,
  type ReactNode,
} from 'react';
import { buildPath, parseRoute, type Route } from './routes';

/** Returns false to cancel navigation, or true to allow it. */
export type NavigationBlocker = (nextUrl: string, currentUrl: string) => boolean;

export interface NavigateOptions {
  replace?: boolean;
}

export type QueryPatch = Record<string, string | number | null | undefined>;

export interface RouterContextValue {
  route: Route;
  navigate: (to: Route | string, options?: NavigateOptions) => void;
  replace: (to: Route | string) => void;
  back: () => void;
  updateQuery: (patch: QueryPatch, options?: NavigateOptions) => void;
  registerBlocker: (blocker: NavigationBlocker) => () => void;
}

interface LocationSnapshot {
  pathname: string;
  search: string;
  hash: string;
}

const RouterContext = createContext<RouterContextValue | null>(null);

function readLocation(): LocationSnapshot {
  if (typeof window === 'undefined') {
    return { pathname: '/', search: '', hash: '' };
  }
  return {
    pathname: window.location.pathname,
    search: window.location.search,
    hash: window.location.hash,
  };
}

function formatUrl(loc: LocationSnapshot): string {
  return `${loc.pathname}${loc.search}${loc.hash}`;
}

function toRelativeUrl(to: Route | string): string {
  const raw = typeof to === 'string' ? to : buildPath(to);
  if (typeof window === 'undefined') {
    return raw.startsWith('/') ? raw : `/${raw}`;
  }
  const resolved = new URL(raw, window.location.origin);
  if (resolved.origin !== window.location.origin) {
    return raw;
  }
  return `${resolved.pathname}${resolved.search}${resolved.hash}`;
}

export interface RouterProviderProps {
  children: ReactNode;
  redirectRootTo?: string;
}

export function RouterProvider({ children, redirectRootTo }: RouterProviderProps) {
  const [location, setLocation] = useState<LocationSnapshot>(readLocation);
  const lastUrlRef = useRef<string>(formatUrl(location));
  const blockersRef = useRef<Set<NavigationBlocker>>(new Set());

  const canNavigate = useCallback((nextUrl: string, currentUrl: string): boolean => {
    if (nextUrl === currentUrl) return true;
    for (const blocker of blockersRef.current) {
      if (blocker(nextUrl, currentUrl) === false) {
        return false;
      }
    }
    return true;
  }, []);

  const navigate = useCallback(
    (to: Route | string, options?: NavigateOptions) => {
      if (typeof window === 'undefined') return;
      const nextUrl = toRelativeUrl(to);
      const currentUrl = formatUrl(readLocation());
      if (nextUrl !== currentUrl && !canNavigate(nextUrl, currentUrl)) {
        return;
      }
      if (options?.replace) {
        window.history.replaceState(null, '', nextUrl);
      } else if (nextUrl !== currentUrl) {
        window.history.pushState(null, '', nextUrl);
      }
      const nextLoc = readLocation();
      lastUrlRef.current = formatUrl(nextLoc);
      setLocation(nextLoc);
    },
    [canNavigate],
  );

  const replace = useCallback(
    (to: Route | string) => {
      navigate(to, { replace: true });
    },
    [navigate],
  );

  const back = useCallback(() => {
    if (typeof window === 'undefined') return;
    if (window.history.length > 1) {
      window.history.back();
    } else {
      navigate('/today', { replace: true });
    }
  }, [navigate]);

  const updateQuery = useCallback(
    (patch: QueryPatch, options?: NavigateOptions) => {
      if (typeof window === 'undefined') return;
      const loc = readLocation();
      const params = new URLSearchParams(loc.search);
      for (const [key, value] of Object.entries(patch)) {
        if (value === undefined || value === null || value === '') {
          params.delete(key);
        } else {
          params.set(key, String(value));
        }
      }
      const qs = params.toString();
      const nextUrl = `${loc.pathname}${qs ? `?${qs}` : ''}${loc.hash}`;
      navigate(nextUrl, { replace: options?.replace ?? true });
    },
    [navigate],
  );

  const registerBlocker = useCallback((blocker: NavigationBlocker) => {
    blockersRef.current.add(blocker);
    return () => {
      blockersRef.current.delete(blocker);
    };
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onPopState = () => {
      const nextLoc = readLocation();
      const nextUrl = formatUrl(nextLoc);
      if (!canNavigate(nextUrl, lastUrlRef.current)) {
        window.history.pushState(null, '', lastUrlRef.current);
        return;
      }
      lastUrlRef.current = nextUrl;
      setLocation(nextLoc);
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [canNavigate]);

  const route = useMemo(
    () => parseRoute(location.pathname, location.search),
    [location.pathname, location.search],
  );

  useEffect(() => {
    if (route.name === 'root' && redirectRootTo) {
      replace(redirectRootTo);
    }
  }, [route.name, redirectRootTo, replace]);

  const value = useMemo<RouterContextValue>(
    () => ({ route, navigate, replace, back, updateQuery, registerBlocker }),
    [route, navigate, replace, back, updateQuery, registerBlocker],
  );

  return <RouterContext.Provider value={value}>{children}</RouterContext.Provider>;
}

export function useRouter(): RouterContextValue {
  const ctx = useContext(RouterContext);
  if (!ctx) {
    throw new Error('useRouter must be used inside <RouterProvider>');
  }
  return ctx;
}

export interface LinkProps extends Omit<AnchorHTMLAttributes<HTMLAnchorElement>, 'href'> {
  to: Route | string;
  replace?: boolean;
}

export const Link = forwardRef<HTMLAnchorElement, LinkProps>(function Link(
  { to, replace: shouldReplace, onClick, target, ...rest },
  ref,
) {
  const { navigate } = useRouter();
  const href = typeof to === 'string' ? to : buildPath(to);

  const handleClick = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      (target && target !== '_self')
    ) {
      return;
    }
    event.preventDefault();
    navigate(href, { replace: shouldReplace });
  };

  return <a ref={ref} href={href} target={target} onClick={handleClick} {...rest} />;
});
