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
