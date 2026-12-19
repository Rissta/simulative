package com.example.forecast.config;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.core.userdetails.User;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.provisioning.InMemoryUserDetailsManager;
import org.springframework.security.web.SecurityFilterChain;

@Configuration
class ForecastSecurity {
    @Bean
    SecurityFilterChain routes(HttpSecurity http) throws Exception {
        return http
                .authorizeHttpRequests(requests -> requests
                        .requestMatchers("/", "/forecast", "/login", "/forecast.css", "/error").permitAll()
                        .requestMatchers("/parser", "/parser/**", "/parser.css", "/parser.js").hasRole("ADMIN")
                        .anyRequest().denyAll())
                .formLogin(login -> login.loginPage("/login").defaultSuccessUrl("/parser", true).permitAll())
                .logout(logout -> logout.logoutSuccessUrl("/"))
                .build();
    }

    @Bean
    UserDetailsService administrator(@Value("${forecast.admin.username}") String name,
                                     @Value("${forecast.admin.password}") String password) {
        if (password.isBlank()) {
            throw new IllegalStateException("Укажите пароль администратора в backend/.env или FORECAST_ADMIN_PASSWORD.");
        }
        String encoded = "{bcrypt}" + new BCryptPasswordEncoder().encode(password);
        return new InMemoryUserDetailsManager(User.withUsername(name).password(encoded).roles("ADMIN").build());
    }
}
