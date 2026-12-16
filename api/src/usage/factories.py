from decimal import Decimal

import factory
from factory.django import DjangoModelFactory

from .models import UsageLedger, UsagePurpose


class UsageLedgerFactory(DjangoModelFactory[UsageLedger]):
    """Runの利用量の記録。持ち主・計上先・モデル設定の版はRunから取る"""

    class Meta:
        model = UsageLedger

    run = factory.SubFactory("run.factories.RunFactory")
    owner = factory.SelfAttribute("run.owner")
    budget = factory.SelfAttribute("run.budget")
    model_version = factory.SelfAttribute("run.model_version")
    purpose = UsagePurpose.STEP
    input_tokens = 0
    output_tokens = 0
    cost = Decimal("0.01")
