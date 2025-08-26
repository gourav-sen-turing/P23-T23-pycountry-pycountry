import json
import logging
import threading
import warnings
from typing import Any, Iterator, List, Optional, Type, Union

logger = logging.getLogger("pycountry.db")


class Data:
    def __init__(self, **fields: str):
        self._fields = fields

    def __getattr__(self, key):
        if key in self._fields:
            return self._fields[key]
        raise AttributeError()

    def __setattr__(self, key: str, value: str) -> None:
        if key != "_fields":
            self._fields[key] = value
        super().__setattr__(key, value)

    def __repr__(self) -> str:
        cls_name = self.__class__.__name__
        fields = ", ".join("%s=%r" % i for i in sorted(self._fields.items()))
        return f"{cls_name}({fields})"

    def __dir__(self) -> List[str]:
        return dir(self.__class__) + list(self._fields)

    def __iter__(self):
        """Iterate over all fields to support dict() conversion."""
        for field, value in self._fields.items():
            yield field, value


class Country(Data):
    def __getattr__(self, key):
        if key in self._fields:
            return self._fields[key]
        elif key in ("common_name", "official_name"):
            # Fallback to 'name' if common_name or official_name are not present
            return self._fields.get("name", None)
        else:
            raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{key}'")


class Subdivision(Data):
    pass


def lazy_load(f):
    def load_if_needed(self, *args, **kw):
        if not self._is_loaded:
            with self._load_lock:
                self._load()
        return f(self, *args, **kw)

    return load_if_needed


class Database:
    data_class: Union[Type, str]
    root_key: Optional[str] = None
    no_index: List[str] = []

    def __init__(self, filename: str) -> None:
        self.filename = filename
        self._is_loaded = False
        self._load_lock = threading.Lock()

        if isinstance(self.data_class, str):
            self.factory = type(self.data_class, (Data,), {})
        else:
            self.factory = self.data_class

    def _clear(self):
        self._is_loaded = False
        self.objects = []
        self.index_names = set()
        self.indices = {}

    def _load(self) -> None:
        if self._is_loaded:
            # Help keeping the _load_if_needed code easier
            # to read.
            return
        self._clear()

        with open(self.filename, encoding="utf-8") as f:
            tree = json.load(f)

        for entry in tree[self.root_key]:
            obj = self.factory(**entry)
            self.objects.append(obj)
            # Inject into index.
            for key, value in entry.items():
                if key in self.no_index:
                    continue
                # Lookups and searches are case insensitive. Normalize
                # here.
                index = self.indices.setdefault(key, {})
                value = value.lower()
                if value in index:
                    logger.debug(
                        "%s %r already taken in index %r and will be "
                        "ignored. This is an error in the databases."
                        % (self.factory.__name__, value, key)
                    )
                index[value] = obj

        self._is_loaded = True

    # Public API

    @lazy_load
    def add_entry(self, **kw):
        """Add a new entry to the database."""
        obj = self.factory(**kw)
        self.objects.append(obj)

        # Update indices
        for key, value in kw.items():
            if key in self.no_index:
                continue
            index = self.indices.setdefault(key, {})
            value_lower = str(value).lower()
            if value_lower in index:
                logger.debug(
                    "%s %r already taken in index %r and will be "
                    "ignored. This is an error in the databases."
                    % (self.factory.__name__, value_lower, key)
                )
            index[value_lower] = obj

        return obj

    @lazy_load
    def remove_entry(self, **kw):
        """Remove an entry from the database."""
        if len(kw) != 1:
            raise TypeError("Only one criteria may be given")

        field, value = list(kw.items())[0]

        # Find the object to remove
        obj_to_remove = self.get(**{field: value})
        if obj_to_remove is None:
            raise KeyError(f"Entry with {field}='{value}' not found and cannot be removed")

        # Remove from objects list
        self.objects.remove(obj_to_remove)

        # Remove from indices
        for key, index in self.indices.items():
            if hasattr(obj_to_remove, key):
                attr_value = getattr(obj_to_remove, key)
                if attr_value is not None:
                    value_lower = str(attr_value).lower()
                    if value_lower in index and index[value_lower] == obj_to_remove:
                        del index[value_lower]

    @lazy_load
    def __iter__(self) -> Iterator["Database"]:
        return iter(self.objects)

    @lazy_load
    def __len__(self) -> int:
        return len(self.objects)

    @lazy_load
    def get(self, **kw: Optional[str]) -> Optional[Any]:
        kw.setdefault("default", None)
        default = kw.pop("default")
        if len(kw) != 1:
            raise TypeError("Only one criteria may be given")
        field, value = kw.popitem()
        if not isinstance(value, str):
            raise LookupError()
        # Normalize for case-insensitivity
        value = value.lower()
        index = self.indices[field]
        try:
            return index[value]
        except KeyError:
            # Pythonic APIs implementing     get() shouldn't raise KeyErrors.
            # Those are a bit unexpected and they should rather support
            # returning `None` by default and allow customization.
            return default

    @lazy_load
    def lookup(self, value: str) -> Type:
        if not isinstance(value, str):
            raise LookupError()

        # Normalize for case-insensitivity
        value = value.lower()

        # Use indexes first
        for key in self.indices:
            try:
                return self.indices[key][value]
            except LookupError:
                pass

        # Use non-indexed values now. Avoid going through indexed values.
        for candidate in self:
            for k in self.no_index:
                v = candidate._fields.get(k)
                if v is None:
                    continue
                if v.lower() == value:
                    return candidate

        raise LookupError("Could not find a record for %r" % value)
