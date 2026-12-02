from django import forms
from django.utils import timezone

from .models import Employee


class DateInput(forms.DateInput):
    input_type = "date"


class DelegationForm(forms.Form):
    delegate = forms.ModelChoiceField(queryset=Employee.objects.none())
    start_date = forms.DateField(widget=DateInput())
    end_date = forms.DateField(widget=DateInput(), help_text="Inclusive.")

    def __init__(self, *args, delegator: Employee, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate()
        self.fields["delegate"].queryset = (
            Employee.objects.exclude(pk=delegator.pk)
            .exclude(end_date__lt=today)
            .select_related("user")
        )
        self.fields["start_date"].initial = today
