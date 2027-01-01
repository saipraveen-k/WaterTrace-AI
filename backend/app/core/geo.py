import logging

from shapely import wkb

logger = logging.getLogger(__name__)


def read_point(location: str | None) -> tuple[float, float] | None:
    """(latitude, longitude) of a PostGIS point, which Supabase returns as EWKB hex."""
    if not location:
        return None
    try:
        point = wkb.loads(location, hex=True)
        return point.y, point.x
    except Exception:
        logger.warning("Could not read a stored location", exc_info=True)
        return None
