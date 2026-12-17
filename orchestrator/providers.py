"""Provider router with ordered fallback and rate-limit handling."""
from dataclasses import dataclass, field
import time

class ProviderError(Exception): pass
class RateLimited(ProviderError): pass

@dataclass
class Provider:
    name: str
    handler: object  # callable(prompt)->str
    failures: int = 0
    cooldown_until: float = 0.0

@dataclass
class ProviderRouter:
    providers: list
    clock: object = time.monotonic
    def complete(self, prompt):
        errors=[]
        for p in self.providers:
            if self.clock() < p.cooldown_until:
                errors.append(f"{p.name}: cooling down"); continue
            try:
                out=p.handler(prompt); p.failures=0; return p.name, out
            except RateLimited as e:
                p.failures+=1; p.cooldown_until=self.clock()+min(60, 2**p.failures)
                errors.append(f"{p.name}: rate limited")
            except Exception as e:
                p.failures+=1; errors.append(f"{p.name}: {e}")
        raise ProviderError("all providers failed: "+"; ".join(errors))
