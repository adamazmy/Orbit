"""The adapter registry: which adapter class handles which firm.

An explicit dict on purpose (no auto-discovery or plugins): one line per firm,
easy to read and easy to grep. Keys are firm ids from config/firms.yaml.

To add a firm, import its adapter class here and add one line, e.g.
    "wachtell": WachtellAdapter,
"""

from orbit.adapters.base import Adapter
from orbit.adapters.cravath import CravathAdapter
from orbit.adapters.gibson_dunn import GibsonDunnAdapter
from orbit.adapters.king_spalding import KingSpaldingAdapter
from orbit.adapters.kirkland import KirklandAdapter
from orbit.adapters.latham import LathamAdapter
from orbit.adapters.milbank import MilbankAdapter
from orbit.adapters.paul_weiss import PaulWeissAdapter
from orbit.adapters.simpson_thacher import SimpsonThacherAdapter
from orbit.adapters.skadden import SkaddenAdapter
from orbit.adapters.sullivan_cromwell import SullivanCromwellAdapter
from orbit.adapters.weil import WeilAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    "cravath": CravathAdapter,
    "weil": WeilAdapter,
    "milbank": MilbankAdapter,
    "sullivan-cromwell": SullivanCromwellAdapter,
    "paul-weiss": PaulWeissAdapter,
    "kirkland": KirklandAdapter,
    "king-spalding": KingSpaldingAdapter,
    "latham": LathamAdapter,
    "gibson-dunn": GibsonDunnAdapter,
    "skadden": SkaddenAdapter,
    "simpson-thacher": SimpsonThacherAdapter,
}
