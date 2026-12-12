"""Domain errors shared by the server, the database layer and date parsing."""


class CaloriesError(Exception):
    """A domain error the model or the user can act on; its message reaches the model."""
