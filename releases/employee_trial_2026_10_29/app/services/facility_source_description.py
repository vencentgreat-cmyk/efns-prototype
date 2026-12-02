"""Read-only source evidence block shared by the Facility page and AppTest."""
from app.security import AuthorizationError
from data.repositories.base import RepositoryError


def render_source_description(st,repo,facility_id):
    try:
        rows=repo.get_facility_source_descriptions(facility_id)
    except AuthorizationError:
        return
    except RepositoryError as err:
        if isinstance(err.__cause__,AuthorizationError):
            return
        st.warning(str(err))
        return
    if rows.empty:
        return
    with st.expander('Original migration source description'):
        for row in rows.to_dict('records'):
            st.text(row['DESCRIPTION'])
