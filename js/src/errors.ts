export class ModClusterError extends Error {
  constructor(message: string) {
    super(message);
    this.name = new.target.name;
  }
}
export class UnknownModelError extends ModClusterError {}
export class ModelNotAvailableError extends ModClusterError {}
export class MemoryBudgetError extends ModClusterError {}
export class BackendUnavailableError extends ModClusterError {}

/** The API key is missing, rejected, or not allowed (HTTP 401 or 403). */
export class AuthenticationError extends ModClusterError {}

/** The ModCluster API returned a non-2xx response other than 401, 403, or 404. */
export class ModClusterAPIError extends ModClusterError {
  readonly statusCode?: number;
  constructor(message: string, statusCode?: number) {
    super(message);
    this.statusCode = statusCode;
  }
}
