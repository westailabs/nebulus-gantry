import { type ReactNode, useState, useEffect, useCallback } from 'react';
import { Link, NavLink } from 'react-router-dom';
import { useAuthStore } from '../stores/authStore';
import { useUIStore } from '../stores/uiStore';
import { useConfigStore } from '../stores/configStore';
import { SearchModal } from './SearchModal';

function navLinkClass({ isActive }: { isActive: boolean }) {
  return [
    'text-sm rounded px-2 py-1.5 transition-colors duration-200',
    'focus:outline-none focus:ring-2 focus:ring-blue-500/50',
    isActive
      ? 'text-white bg-gray-700 font-medium'
      : 'text-gray-400 hover:text-gray-200 hover:bg-gray-700/60',
  ].join(' ');
}

interface LayoutProps {

  children: ReactNode;
}

export function Layout({ children }: LayoutProps) {
  const { user, logout } = useAuthStore();
  const [isSearchOpen, setIsSearchOpen] = useState(false);
  const { isSidebarOpen, toggleSidebar, closeSidebar, overlordAvailable, checkOverlord } = useUIStore();
  // CPA demo mode: show the configured fictional firm name next to the product mark.
  const demoFirmName = useConfigStore((s) => (s.demoMode ? s.firmName : ''));

  // Probe Overlord availability once on mount
  useEffect(() => {
    if (user?.role === 'admin' && overlordAvailable === null) {
      checkOverlord();
    }
  }, [user, overlordAvailable, checkOverlord]);

  const openSearch = useCallback(() => setIsSearchOpen(true), []);
  const closeSearch = useCallback(() => setIsSearchOpen(false), []);

  // Close sidebar when resizing to desktop
  useEffect(() => {
    const handleResize = () => {
      if (window.innerWidth >= 768) {
        closeSidebar();
      }
    };
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, [closeSidebar]);

  // Global keyboard shortcut: Ctrl+K / Cmd+K
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'k') {
        e.preventDefault();
        setIsSearchOpen((prev) => !prev);
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, []);

  return (
    <div className="min-h-screen bg-gray-900">
      {/* Header */}
      <header className="bg-gray-800 border-b border-gray-700">
        <div className="px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-3">
            {/* Hamburger menu for mobile */}
            <button
              onClick={toggleSidebar}
              className="md:hidden p-1.5 text-gray-400 hover:text-gray-200 rounded-lg hover:bg-gray-700 transition-colors duration-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
              aria-label="Toggle sidebar"
            >
              <svg
                className="w-5 h-5"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
              >
                {isSidebarOpen ? (
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M6 18L18 6M6 6l12 12"
                  />
                ) : (
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M4 6h16M4 12h16M4 18h16"
                  />
                )}
              </svg>
            </button>

            <Link
              to="/"
              aria-label="Gantry home"
              className="flex items-center gap-2 text-n-text rounded px-1 -ml-1 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
            >
              <svg className="h-4 w-4 opacity-90" viewBox="0 0 128 128" fill="none" stroke="currentColor" strokeWidth={10} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M24 72H48L62 36L78 92L90 52H108" />
              </svg>
              <span className="text-sm tracking-[0.12em] font-semibold">
                NEBULUS <span className="text-n-text-secondary font-medium">GANTRY</span>
              </span>
            </Link>
            {demoFirmName && (
              <span className="hidden sm:inline text-sm text-n-text-secondary border-l border-gray-600 pl-3" data-testid="header-firm-name">
                {demoFirmName}
              </span>
            )}
          </div>

          <div className="flex items-center gap-3">
            {/* Search button */}
            <button
              onClick={openSearch}
              className="flex items-center gap-2 px-3 py-1.5 text-sm text-gray-400 bg-gray-700 border border-gray-600 rounded-lg hover:bg-gray-600 hover:text-gray-200 transition-colors duration-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
              title="Search threads (Ctrl+K)"
            >
              <svg
                className="w-4 h-4"
                fill="none"
                stroke="currentColor"
                viewBox="0 0 24 24"
              >
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={2}
                  d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
                />
              </svg>
              <span className="hidden sm:inline">Search</span>
              <kbd className="hidden sm:inline-block px-1.5 py-0.5 text-xs text-gray-400 bg-gray-800 rounded border border-gray-600">
                Ctrl+K
              </kbd>
            </button>

            {user && (
              <nav aria-label="Main" className="flex items-center gap-1 sm:gap-2">
                <NavLink to="/" end className={navLinkClass}>
                  Home
                </NavLink>
                <NavLink to="/tasks" className={navLinkClass}>
                  Tasks
                </NavLink>
                {user.role === 'admin' && (
                  <>
                    {overlordAvailable && (
                      <NavLink to="/overlord" className={navLinkClass}>
                        Overlord
                      </NavLink>
                    )}
                    <NavLink to="/orchestrator" className={navLinkClass}>
                      Orchestrator
                    </NavLink>
                    <NavLink to="/admin" className={navLinkClass}>
                      Admin
                    </NavLink>
                  </>
                )}
                <NavLink
                  to="/settings"
                  className={({ isActive }) =>
                    `${navLinkClass({ isActive })} flex items-center gap-1.5`
                  }
                  title={user.display_name}
                >
                  <span className="w-6 h-6 rounded-full bg-blue-600 flex items-center justify-center text-xs font-medium text-white">
                    {user.display_name.charAt(0).toUpperCase()}
                  </span>
                  <span className="hidden sm:inline">
                    {user.display_name}
                  </span>
                </NavLink>
                <button
                  onClick={() => logout()}
                  className="text-sm text-gray-400 hover:text-gray-200 rounded px-2 py-1.5 transition-colors duration-200 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
                >
                  Logout
                </button>
              </nav>
            )}
          </div>
        </div>
      </header>

      {/* Mobile sidebar overlay */}
      {isSidebarOpen && (
        <div
          className="fixed inset-0 z-40 bg-black/50 backdrop-blur-sm md:hidden"
          onClick={closeSidebar}
        />
      )}

      {/* Main content */}
      <main>{children}</main>

      {/* Search Modal */}
      <SearchModal isOpen={isSearchOpen} onClose={closeSearch} />
    </div>
  );
}
