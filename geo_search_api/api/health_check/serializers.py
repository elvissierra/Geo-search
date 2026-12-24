from rest_framework import serializers

CHECK_OK = "ok"
CHECK_UNAVAILABLE = "unavailable"
CHECK_STATES = (CHECK_OK, CHECK_UNAVAILABLE)


class HealthCheckSerializer(serializers.Serializer):
    message = serializers.CharField()


class ReadinessChecksSerializer(serializers.Serializer):
    postgres = serializers.ChoiceField(choices=CHECK_STATES)
    opensearch = serializers.ChoiceField(choices=CHECK_STATES)


class ReadinessSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=CHECK_STATES)
    checks = ReadinessChecksSerializer()
