class Book:
    def __init__(self, title):
        self.title = title

class DVD:
    def __init__(self, title):
        self.title = title

class LibraryItemFactory:
    @staticmethod
    def create_item(item_type, title):
        if item_type == "book":
            return Book(title)
        elif item_type == "dvd":
            return DVD(title)
        else:
            raise ValueError("Invalid item type")


class _Car:
    def drive(self):
        return "Driving a car"


class _Bike:
    def drive(self):
        return "Riding a bike"


class _Truck:
    def drive(self):
        return "Driving a truck"


class VehicleFactory:
    @staticmethod
    def create_vehicle(vehicle_type):
        if vehicle_type == "car":
            return _Car()
        if vehicle_type == "bike":
            return _Bike()
        if vehicle_type == "truck":
            return _Truck()
        raise ValueError("Invalid vehicle type")
