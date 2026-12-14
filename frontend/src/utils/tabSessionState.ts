// Aislamiento de proyecto y sesion activa por pestana del navegador.
// Prioridad por pestana: parametros URL (?project=...&session=...) -> sessionStorage -> localStorage (solo seed inicial).

const TAB_PROJECT_KEY = 'graviqwen4.tabProjectId';
const TAB_SESSION_KEY = 'graviqwen4.tabSessionId';
const TAB_SESSION_BY_PROJ_PREFIX = 'graviqwen4.tabSession:';

const LAST_PROJECT_KEY = 'graviqwen4.lastProjectId';
const ACTIVE_SESSION_BY_PROJ_PREFIX = 'graviqwen4.activeSession:';

export interface InitialTabTarget {
  projectId: string | null;
  sessionId: string | null;
}

function encodeProjectToken(projectId: string, isScratch: boolean): string {
  return isScratch ? '__scratch__' : projectId;
}

function updateTabUrlParams(projectToken: string, sessionId: string | null): void {
  try {
    const url = new URL(window.location.href);
    url.searchParams.set('project', projectToken);
    if (sessionId) {
      url.searchParams.set('session', sessionId);
    } else {
      url.searchParams.delete('session');
    }
    window.history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`);
  } catch {
    // Ignorar en entornos sin history API
  }
}

export function readInitialTabLocation(): InitialTabTarget {
  try {
    const params = new URLSearchParams(window.location.search);
    const urlProj = params.get('project');
    const urlSess = params.get('session');
    if (urlProj) {
      return {
        projectId: urlProj,
        sessionId: urlSess || null,
      };
    }
  } catch {
    // Ignorar error leyendo URL
  }

  try {
    const tabProj = window.sessionStorage.getItem(TAB_PROJECT_KEY);
    if (tabProj) {
      const tabSess =
        window.sessionStorage.getItem(`${TAB_SESSION_BY_PROJ_PREFIX}${tabProj}`) ??
        window.sessionStorage.getItem(TAB_SESSION_KEY);
      return {
        projectId: tabProj,
        sessionId: tabSess || null,
      };
    }
  } catch {
    // Ignorar si sessionStorage no esta disponible
  }

  try {
    const lastProj = window.localStorage.getItem(LAST_PROJECT_KEY);
    return {
      projectId: lastProj || null,
      sessionId: null,
    };
  } catch {
    return { projectId: null, sessionId: null };
  }
}

export function writeTabProject(projectId: string, isScratch: boolean): void {
  const token = encodeProjectToken(projectId, isScratch);
  try {
    window.sessionStorage.setItem(TAB_PROJECT_KEY, token);
    window.sessionStorage.removeItem(TAB_SESSION_KEY);
  } catch {
    // Ignorar si sessionStorage no esta disponible
  }
  try {
    window.localStorage.setItem(LAST_PROJECT_KEY, token);
  } catch {
    // Ignorar si localStorage no esta disponible
  }
  updateTabUrlParams(token, null);
}

export function readPreferredSessionForProject(projectId: string, isScratch: boolean): string | null {
  const token = encodeProjectToken(projectId, isScratch);
  try {
    const params = new URLSearchParams(window.location.search);
    const urlProj = params.get('project');
    const urlSess = params.get('session');
    if (urlSess && (!urlProj || urlProj === token || urlProj === projectId)) {
      return urlSess;
    }
  } catch {
    // Ignorar error leyendo URL
  }

  try {
    const tabSess =
      window.sessionStorage.getItem(`${TAB_SESSION_BY_PROJ_PREFIX}${projectId}`) ??
      window.sessionStorage.getItem(`${TAB_SESSION_BY_PROJ_PREFIX}${token}`);
    if (tabSess) return tabSess;
  } catch {
    // Ignorar si sessionStorage no esta disponible
  }

  try {
    return window.localStorage.getItem(`${ACTIVE_SESSION_BY_PROJ_PREFIX}${projectId}`);
  } catch {
    return null;
  }
}

export function writeTabSession(projectId: string, sessionId: string, isScratch: boolean): void {
  const token = encodeProjectToken(projectId, isScratch);
  try {
    window.sessionStorage.setItem(TAB_PROJECT_KEY, token);
    window.sessionStorage.setItem(TAB_SESSION_KEY, sessionId);
    window.sessionStorage.setItem(`${TAB_SESSION_BY_PROJ_PREFIX}${projectId}`, sessionId);
  } catch {
    // Ignorar si sessionStorage no esta disponible
  }
  try {
    window.localStorage.setItem(`${ACTIVE_SESSION_BY_PROJ_PREFIX}${projectId}`, sessionId);
  } catch {
    // Ignorar si localStorage no esta disponible
  }
  updateTabUrlParams(token, sessionId);
}
