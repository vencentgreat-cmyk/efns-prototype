"""One replaceable source for both unconfirmed legacy Disposal lookups."""
from app.services.flock_form_fields import role_account_names


OTHER_DISPOSAL = 'Other (type below)'


def legacy_disposal_choices(repo):
    """Both lookups use Disposal Plant Accounts; no category inference or status filter."""
    return list(role_account_names(repo.get_accounts(), 'DISPOSAL_PLANT_ROLE')[1:])
