import copy

class BookPrototype:
    def __init__(self, title, author):
        self.title = title
        self.author = author

    def clone(self):
        return copy.deepcopy(self)


class Circle:
    def __init__(self, radius=1):
        self.radius = radius


class ShapeCache:
    _shapes = {}

    @classmethod
    def load_cache(cls):
        cls._shapes["circle"] = Circle(1)

    @classmethod
    def get_shape(cls, shape_id):
        return copy.deepcopy(cls._shapes[shape_id])
